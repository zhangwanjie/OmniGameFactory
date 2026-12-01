import fs from 'node:fs/promises';
import http from 'node:http';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
const result={kind:'real_current_review_readonly_no_generation',cases:[],page_errors:[],console_errors:[],review_writes:0,model_calls:0};
let browser,context;
async function get(path){return new Promise((resolve,reject)=>{const r=http.request({socketPath:'/input/review.sock',path,headers:{host:'testserver'}},s=>{const b=[];s.on('data',x=>b.push(x));s.on('end',()=>resolve({status:s.statusCode,contentType:s.headers['content-type'],body:Buffer.concat(b)}))});r.on('error',reject);r.end()})}
async function test(id,fn){try{await fn();result.cases.push({id,status:'passed'})}catch(e){result.cases.push({id,status:'failed',error:String(e)});throw e}}
try{
 browser=await chromium.launch({headless:true,chromiumSandbox:true});context=await browser.newContext({viewport:{width:1360,height:1050},serviceWorkers:'block'});await context.tracing.start({screenshots:true,snapshots:true,sources:true});
 await context.route('**/*',async route=>{const u=new URL(route.request().url());if(u.origin!=='http://localhost'||route.request().method()!=='GET')return route.abort();await route.fulfill(await get(u.pathname))});
 const page=await context.newPage();page.on('pageerror',e=>result.page_errors.push(String(e)));page.on('console',e=>{if(e.type()==='error')result.console_errors.push(e.text())});await page.goto('http://localhost/');await page.locator('#production-results').waitFor();
 const before=JSON.parse((await get('/api/prototype')).body),pid=before.pending_player_package_id;
 const jump=Object.values(before.asset_results).filter(r=>r.target.package_id===pid&&r.target.action_id==='jump').at(-1);assert(jump);result.jump_job_id=jump.job_id;
 const box=page.locator(`[data-result-job="${jump.job_id}"]`);
 await test('LIVE-01-five-slots-preserved',async()=>assert.equal(await page.locator('article').count(),5));
 await test('LIVE-02-jump-real-status',async()=>{assert.equal(jump.execution_status,'SUCCESS');assert.equal(jump.quality_status,'NEEDS_REVISION');assert.equal(jump.decision_status,'WAITING_USER_DECISION');assert((await box.innerText()).includes('foreground_boundary'))});
 await test('LIVE-03-real-failed-mp4-playable',async()=>{const v=box.locator('video').first();await v.evaluate(async e=>{e.muted=true;await e.play()});await page.waitForTimeout(180);assert(await v.evaluate(e=>e.videoWidth===320&&e.currentTime>0));await v.evaluate(e=>e.pause())});
 await test('LIVE-04-problem-frames-visible',async()=>{assert(await box.locator('img').count()>=8);assert(await box.locator('[data-problem-frame]').count()>=3);for(const im of await box.locator('img').all()){await im.evaluate(async e=>{e.loading='eager';if(!e.complete)await new Promise((a,b)=>{e.onload=a;e.onerror=b})});assert(await im.evaluate(e=>e.naturalWidth===320))}assert(jump.checks.filter(c=>c.passed===false&&c.check==='foreground_boundary').length>=3)});
 await test('LIVE-05-user-controls-no-click',async()=>{assert(await box.locator('[data-result-decision="same"]').isEnabled());assert(await box.locator('[data-result-decision="defer"]').isEnabled());assert(await box.locator('[data-result-decision="abandon"]').isDisabled());assert(await box.locator('[data-result-decision="postprocess"]').isDisabled());assert(await page.locator('[data-continue-independent]').isEnabled())});
 await test('LIVE-06-approved-actions-retained',async()=>{const p=before.player_action_packages[pid];assert.equal(p.actions.idle.at(-1).review_status,'APPROVED');assert.equal(p.actions.run.at(-1).review_status,'APPROVED');assert.equal(p.actions.run.at(-1).asset_id,'asset_f360b174cbe24d719487fd4d0003dee2');assert(!p.actions.shoot?.length)});
 await test('LIVE-07-binding-blocked-old-play-retained',async()=>{assert(await page.locator('#bind').isDisabled());assert(await page.locator('#play').isVisible())});
 await test('LIVE-08-no-mutations-or-errors',async()=>{const after=JSON.parse((await get('/api/prototype')).body);assert.deepEqual(after.jobs,before.jobs);assert.deepEqual(after.assets,before.assets);assert.deepEqual(after.reviews,before.reviews);assert.equal(result.page_errors.length,0);assert.equal(result.console_errors.length,0)});
 await box.scrollIntoViewIfNeeded();await box.screenshot({path:'/output/current-jump-result-controls.png'});result.passed=true;
}catch(e){result.passed=false;result.error=e.stack}
finally{if(context)await context.tracing.stop({path:'/output/trace.zip'});if(browser)await browser.close();await fs.writeFile('/output/result.json',JSON.stringify(result,null,2))}
if(!result.passed)process.exitCode=1;
