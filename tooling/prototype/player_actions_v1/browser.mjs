import fs from 'node:fs/promises';
import http from 'node:http';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
const result={kind:'real_player_action_package_review_readonly',cases:[],page_errors:[],console_errors:[],review_writes:0,model_calls:0};
let browser,context;
async function get(path){return new Promise((resolve,reject)=>{const r=http.request({socketPath:'/input/review.sock',path,headers:{host:'testserver'}},s=>{const b=[];s.on('data',x=>b.push(x));s.on('end',()=>resolve({status:s.statusCode,contentType:s.headers['content-type'],body:Buffer.concat(b)}))});r.on('error',reject);r.end()})}
async function test(id,fn){try{await fn();result.cases.push({id,status:'passed'})}catch(e){result.cases.push({id,status:'failed',error:String(e)});throw e}}
try{
 browser=await chromium.launch({headless:true,chromiumSandbox:true});context=await browser.newContext({viewport:{width:1360,height:1000},serviceWorkers:'block'});await context.tracing.start({screenshots:true,snapshots:true,sources:true});
 await context.route('**/*',async route=>{const u=new URL(route.request().url());if(u.origin!=='http://localhost'||route.request().method()!=='GET')return route.abort();await route.fulfill(await get(u.pathname))});
 const page=await context.newPage();page.on('pageerror',e=>result.page_errors.push(String(e)));page.on('console',e=>{if(e.type()==='error')result.console_errors.push(e.text())});await page.goto('http://localhost/');await page.locator('[data-player-package]').waitFor();
 await test('ACTION-UI-01',async()=>assert.equal(await page.locator('article').count(),5));
 await test('ACTION-UI-02',async()=>{const data=JSON.parse((await get('/api/prototype')).body);const p=data.player_action_packages[data.pending_player_package_id||data.active_player_package_id];result.package_id=p.package_id;result.action_statuses=Object.fromEntries(Object.entries(p.actions).map(([k,v])=>[k,v.at(-1).review_status]));assert.equal(await page.locator('[data-player-package] [data-action]').count(),p.contract.actions.length);assert.equal(p.actions.run.at(-1).asset_id,'asset_f360b174cbe24d719487fd4d0003dee2')});
 await test('ACTION-UI-03',async()=>{const box=page.locator('[data-action="run"]'),animation=box.locator('[data-action-animation]');const button=box.locator('[data-action-pause]');await button.click();const f=Number(await animation.getAttribute('data-frame'));await page.waitForTimeout(150);assert.equal(Number(await animation.getAttribute('data-frame')),f);await box.locator('[data-action-step="1"]').click();assert.equal(Number(await animation.getAttribute('data-frame')),(f+1)%8);await box.locator('[data-action-step="-1"]').click();assert.equal(Number(await animation.getAttribute('data-frame')),f);await button.click()});
 await test('ACTION-UI-04',async()=>{assert(await page.locator('#bind').isDisabled());assert(await page.locator('#play').isVisible())});
 await test('ACTION-UI-05',async()=>{for(const image of await page.locator('[data-player-package] img').all()){await image.evaluate(async e=>{if(!e.complete)await new Promise((r,j)=>{e.onload=r;e.onerror=j})});assert(await image.evaluate(e=>e.naturalWidth>0))}});
 await test('ACTION-UI-06',async()=>{for(const video of await page.locator('[data-player-package] video').all()){await video.evaluate(async v=>{v.muted=true;await v.play()});await page.waitForTimeout(120);assert(await video.evaluate(v=>v.videoWidth===320&&v.currentTime>0));await video.evaluate(v=>v.pause())}});
 await test('ACTION-UI-07',async()=>{assert.equal(result.page_errors.length,0);assert.equal(result.console_errors.length,0)});
 await page.screenshot({path:'/output/player-action-review.png',fullPage:true});result.passed=true;
}catch(e){result.passed=false;result.error=e.stack}
finally{if(context)await context.tracing.stop({path:'/output/trace.zip'});if(browser)await browser.close();await fs.writeFile('/output/result.json',JSON.stringify(result,null,2))}
if(!result.passed)process.exitCode=1;
