// Host-owned Playwright driver. This file runs inside the isolated container.
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { chromium } from 'playwright';
import { observe } from './observe.mjs';
import { playSuite } from './suite.mjs';
import { playApiSuite } from './api-suite.mjs';
import { playBodySuite } from './body-suite.mjs';
import { playReviewSuite } from './review-suite.mjs';
import { playAirSuite } from './air-suite.mjs';

const hash = data => crypto.createHash('sha256').update(data).digest('hex');
const output = '/output';
const input = '/input';
const origin = 'http://127.0.0.1:18943';
const policy = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; worker-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'";
let browser, context;
let catalogName='cases.json';
const result = { schema_version:'1', scope:'h3_browser', started_at:new Date().toISOString(),
  browser_started:false, browser_played:false, tests_passed:false, deliverable:false, cases:[],
  runtime_errors:[], console_errors:[], network:{allowed:[],blocked:[],failed:[]}, screenshots:[] };
const append = (list, value) => { if (list.length < 30) list.push(value); };
async function regular(file, max) {
  const info=await fs.lstat(file);
  if(!info.isFile() || info.isSymbolicLink() || info.nlink!==1 || info.size>max) throw new Error('Invalid browser input or evidence file');
  return fs.readFile(file);
}
async function procSandbox() {
  const processes=[];
  const session=await browser.newBrowserCDPSession();
  try {
    const {processInfo}=await session.send('SystemInfo.getProcessInfo');
    const {arguments:args}=await session.send('Browser.getBrowserCommandLine');
    const disabled=args.some(arg=>['--no-sandbox','--disable-seccomp-filter-sandbox','--disable-namespace-sandbox'].includes(arg));
    result.browser_command_line_sha256=hash(Buffer.from(JSON.stringify(args)));
    result.process_probe=[];
    for(const process of processInfo.filter(p=>p.type==='renderer')) {
      if(!Number.isSafeInteger(process.id)||process.id<=0) throw new Error('Invalid renderer process ID');
      try {
        const status=await fs.readFile(`/proc/${process.id}/status`,'utf8');
        processes.push({pid:process.id,uid:status.match(/^Uid:\s+(\d+)/m)?.[1],
          seccomp:status.match(/^Seccomp:\s+(\d+)/m)?.[1],
          seccomp_filters:status.match(/^Seccomp_filters:\s+(\d+)/m)?.[1],
          no_new_privs:status.match(/^NoNewPrivs:\s+(\d+)/m)?.[1],no_sandbox:disabled});
      } catch(error) { result.process_probe.push({pid:process.id,error_code:error.code}); }
    }
  } finally { await session.detach(); }
  return processes;
}
const sandboxInvalid=p=>!/^\d+$/.test(p.uid??'')||p.uid==='0'||p.seccomp!=='2'||p.no_new_privs!=='1'||p.no_sandbox
  || !/^\d+$/.test(p.seccomp_filters??'') || Number(p.seccomp_filters)<=Number(result.outer_process?.seccomp_filters??Infinity);
async function main() {
  const contract=JSON.parse(await regular(path.join(output,'input-contract.json'),128*1024));
  const packageInfo=JSON.parse(await regular('/tool/node_modules/playwright/package.json',64*1024));
  if(packageInfo.version!=='1.64.1') throw new Error('Unexpected Playwright dependency version');
  result.playwright_version=packageInfo.version;
  result.mode=contract.mode; result.source_sha256=contract.source_sha256;
  result.frozen_plan_sha256=contract.frozen_plan_sha256;
  const assets=new Map();
  for(const [name, entry] of Object.entries(contract.files)) {
    if(!/^(?:[a-zA-Z0-9_-]+\/)*[a-zA-Z0-9_.-]+$/.test(name) || name.split('/').some(p=>p.startsWith('.'))) throw new Error('Invalid browser asset name');
    const data=await regular(path.join(input,name),8*1024*1024);
    if(hash(data)!==entry.sha256 || data.length!==entry.bytes) throw new Error('Browser input hash mismatch');
    assets.set(name,data);
  }
  // Chromium's sandbox must work. There is no --no-sandbox fallback.
  browser=await chromium.launch({headless:true, chromiumSandbox:true, timeout:20000,
    args:['--enable-automation','--force-webrtc-ip-handling-policy=disable_non_proxied_udp']});
  result.browser_started=true; result.browser_version=browser.version();
  context=await browser.newContext({viewport:{width:1100,height:900}, serviceWorkers:'block',
    acceptDownloads:false, permissions:[], bypassCSP:false, locale:'en-US'});
  context.setDefaultTimeout(3000);
  await context.routeWebSocket('**/*',ws=>{ append(result.network.blocked,'websocket'); ws.close(); });
  await context.route('**/*',async route=>{
    const request=route.request();
    const url=new URL(request.url());
    const name=url.pathname==='/'?'index.html':url.pathname.slice(1);
    if(url.origin===origin && name==='favicon.ico' && !url.search && request.method()==='GET') {
      append(result.network.allowed,'host-empty-favicon'); return route.fulfill({status:204,body:''});
    }
    if(url.origin!==origin || url.search || url.hash || request.method()!=='GET' || !assets.has(name)) {
      append(result.network.blocked,{url:request.url().slice(0,300),method:request.method()});
      return route.abort('blockedbyclient');
    }
    append(result.network.allowed,name);
    const type=({'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8','.svg':'image/svg+xml','.json':'application/json'})[path.extname(name)]??'application/octet-stream';
    return route.fulfill({status:200,contentType:type,body:assets.get(name),headers:{
      'Content-Security-Policy':policy,'X-Content-Type-Options':'nosniff','Cache-Control':'no-store',
      'Cross-Origin-Resource-Policy':'same-origin'}});
  });
  context.on('page',page=>{
    page.on('dialog',dialog=>dialog.dismiss());
    page.on('download',download=>download.cancel());
    page.on('console',msg=>{if(msg.type()==='error') append(result.console_errors,msg.text().slice(0,1000));});
    page.on('pageerror',error=>append(result.runtime_errors,String(error.stack??error.message).slice(0,2400)));
    page.on('requestfailed',request=>append(result.network.failed,{url:request.url().slice(0,300),error:request.failure()?.errorText}));
  });
  await context.tracing.start({screenshots:true,snapshots:true,sources:false});
  await context.addInitScript(observe);
  const page=await context.newPage();
  const outerStatus=await fs.readFile('/proc/self/status','utf8');
  result.outer_process={uid:outerStatus.match(/^Uid:\s+(\d+)/m)?.[1],
    cap_eff:outerStatus.match(/^CapEff:\s+([a-f0-9]+)/m)?.[1],
    cap_prm:outerStatus.match(/^CapPrm:\s+([a-f0-9]+)/m)?.[1],
    cap_bnd:outerStatus.match(/^CapBnd:\s+([a-f0-9]+)/m)?.[1],
    seccomp_filters:outerStatus.match(/^Seccomp_filters:\s+(\d+)/m)?.[1],
    no_new_privs:outerStatus.match(/^NoNewPrivs:\s+(\d+)/m)?.[1]};
  if(result.outer_process.uid==='0' || ['cap_eff','cap_prm','cap_bnd'].some(k=>!/^0+$/.test(result.outer_process[k]??'')) || result.outer_process.no_new_privs!=='1') throw new Error('Outer container unexpectedly has capabilities');
  if(contract.mode==='preflight') {
    await page.goto('about:blank');
    await page.setContent('<!doctype html><title>OGF sandbox preflight</title><p>Trusted browser preflight</p>');
    result.renderer_sandbox=await procSandbox();
    if(!result.renderer_sandbox.length || result.renderer_sandbox.some(sandboxInvalid)) throw new Error('Renderer sandbox could not be independently confirmed');
    // Probe the interception layer with CSP removed only on this host-authored blank page.
    await page.evaluate(async()=>{try{await fetch('http://127.0.0.1:8000/health')}catch{}});
    if(!result.network.blocked.length) throw new Error('Out-of-scope request was not blocked');
    result.preflight_passed=true;
  } else {
    const suites={'mechanical-pet-v1':['cases.json',playSuite],'api-receiver-v1':['api-cases.json',playApiSuite],
      'orb-function-body-v1':['body-cases.json',playBodySuite],'review-evidence-slider-v1':['review-cases.json',playReviewSuite],
      'aircraft-velocity-v1':['air-cases.json',playAirSuite]};
    if(!Object.hasOwn(suites,contract.suite)) throw new Error('Unsupported gameplay adapter');
    const [catalog,play]=suites[contract.suite];catalogName=catalog;
    const cases=JSON.parse(await regular('/tool/'+catalogName,64*1024));
    result.suite_sha256=hash(await regular('/tool/'+catalogName,64*1024));
    const response=await page.goto(origin+'/',{waitUntil:'load',timeout:12000});
    result.document_status=response.status();
    await page.waitForTimeout(500);
    await page.screenshot({path:output+'/startup.png',fullPage:true}); result.screenshots.push('startup.png');
    result.renderer_sandbox=await procSandbox();
    if(!result.renderer_sandbox.length || result.renderer_sandbox.some(sandboxInvalid)) throw new Error('Renderer sandbox missing during gameplay');
    await play(page,cases,item=>result.cases.push(item),
      {runtime:result.runtime_errors,console:result.console_errors},result.network);
    await page.screenshot({path:output+'/final.png',fullPage:true}); result.screenshots.push('final.png');
    result.browser_played=result.cases.some(c=>c.inputs.some(i=>i.type==='keyboard'));
    result.tests_passed=result.cases.length===cases.length && result.cases.every(c=>c.status==='passed');
  }
}
try { await main(); }
catch(error) { result.error=String(error.message).slice(0,2400); process.exitCode=1; }
finally {
  if(context) { try{await context.tracing.stop({path:output+'/trace.zip'});}catch{} await context.close().catch(()=>{}); }
  if(browser) await browser.close().catch(()=>{});
  result.finished_at=new Date().toISOString();
  if(result.mode==='gameplay') {
    const catalogData=await regular('/tool/'+catalogName,64*1024);
    const catalog=JSON.parse(catalogData);
    result.suite_sha256=hash(catalogData);
    const existing=new Map(result.cases.map(c=>[c.id,c]));
    result.cases=catalog.map(spec=>existing.get(spec.id)??{...spec,status:'blocked',inputs:[],observations:[],
      error:'Browser execution ended before this check; no success inferred',started_at:result.started_at,finished_at:result.finished_at});
  }
  result.artifacts=[];
  for(const name of [...result.screenshots,'trace.zip']) {
    try { const data=await regular(output+'/'+name,32*1024*1024); result.artifacts.push({path:name,bytes:data.length,sha256:hash(data)}); } catch{}
  }
  const data=JSON.stringify(result,null,2)+'\n';
  if(Buffer.byteLength(data)>256*1024) {process.exitCode=1; console.error('Browser report exceeded its budget');}
  else { await fs.writeFile(output+'/result.json',data,{flag:'wx'}); console.log(JSON.stringify({browser_started:result.browser_started,tests_passed:result.tests_passed,case_count:result.cases.length,error:result.error})); }
}
