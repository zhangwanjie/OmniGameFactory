import fs from 'node:fs/promises';
import http from 'node:http';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {chromium} from 'playwright';
const result={kind:'real_prototype_review_ui_readonly',cases:[],console_errors:[],page_errors:[],requests:[],model_calls:0};
const hash=b=>crypto.createHash('sha256').update(b).digest('hex');
let browser,context;
async function request(path){return new Promise((resolve,reject)=>{let r=http.request({socketPath:'/input/review.sock',path,method:'GET',headers:{host:'testserver'}},s=>{let c=[];s.on('data',x=>c.push(x));s.on('end',()=>resolve({status:s.statusCode,contentType:s.headers['content-type'],body:Buffer.concat(c)}))});r.on('error',reject);r.setTimeout(15000,()=>r.destroy(Error('Timeout')));r.end()})}
async function test(id,fn){try{await fn();result.cases.push({id,status:'passed'})}catch(e){result.cases.push({id,status:'failed',error:String(e)});throw e}}
try{
 browser=await chromium.launch({headless:true,chromiumSandbox:true});context=await browser.newContext({viewport:{width:1360,height:1000},serviceWorkers:'block'});await context.tracing.start({screenshots:true,snapshots:true,sources:true});
 await context.route('**/*',async route=>{let u=new URL(route.request().url());if(u.origin!=='http://localhost'||route.request().method()!=='GET')return route.abort();let r=await request(u.pathname);result.requests.push({path:u.pathname,status:r.status,sha256:hash(r.body)});await route.fulfill(r)});
 let page=await context.newPage();page.on('pageerror',e=>result.page_errors.push(String(e)));page.on('console',e=>{if(e.type()==='error')result.console_errors.push(e.text())});await page.goto('http://localhost/');await page.locator('article').last().waitFor();
 await test('PROTO-UI-01',async()=>assert.equal(await page.locator('article').count(),5));
 await test('PROTO-UI-02',async()=>assert.match(await page.locator('#identity').textContent(),/6defe56ba7c3b82ff69b4e3879d523289b74b8a08728c49311875e26d133efd1/));
 await test('PROTO-UI-03',async()=>{let images=page.locator('[data-slot="ground"] img,[data-slot="projectile"] img');assert.equal(await images.count(),2);for(let im of await images.all())assert(await im.evaluate(e=>e.complete&&e.naturalWidth>0))});
 await test('PROTO-UI-04',async()=>assert(await page.locator('#bind').isDisabled()));
 await test('PROTO-UI-05',async()=>{for(let s of ['ground','projectile'])assert.equal(await page.locator(`[data-slot="${s}"] button`).count(),3)});
 await test('PROTO-UI-06',async()=>{await page.locator('[data-slot="ground"] textarea').fill('仅录入，不提交：降低纹理对比度');assert.match(await page.locator('[data-slot="ground"] textarea').inputValue(),/降低/)});
 await test('PROTO-UI-07',async()=>{assert.equal(result.page_errors.length,0);assert.equal(result.console_errors.length,0)});
 let shot=await page.screenshot({path:'/output/review.png',fullPage:true});result.screenshot={path:'review.png',sha256:hash(shot),bytes:shot.length};result.passed=true;
}catch(e){result.error=e.stack;result.passed=false}
finally{if(context)await context.tracing.stop({path:'/output/trace.zip'});if(browser)await browser.close();await fs.writeFile('/output/result.json',JSON.stringify(result,null,2))}
if(!result.passed)process.exitCode=1;
