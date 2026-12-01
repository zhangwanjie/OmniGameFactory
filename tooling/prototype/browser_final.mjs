import fs from 'node:fs/promises';
import http from 'node:http';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {chromium} from 'playwright';
const result={kind:'real_final_prototype_ui_readonly',cases:[],console_errors:[],page_errors:[],requests:[],model_calls:0,review_writes:0};
const hash=b=>crypto.createHash('sha256').update(b).digest('hex');
let browser,context;
async function request(path){return new Promise((resolve,reject)=>{const r=http.request({socketPath:'/input/review.sock',path,method:'GET',headers:{host:'testserver'}},s=>{const c=[];s.on('data',x=>c.push(x));s.on('end',()=>resolve({status:s.statusCode,contentType:s.headers['content-type'],body:Buffer.concat(c)}))});r.on('error',reject);r.setTimeout(15000,()=>r.destroy(Error('Timeout')));r.end()})}
async function test(id,fn){try{await fn();result.cases.push({id,status:'passed'})}catch(e){result.cases.push({id,status:'failed',error:String(e)});throw e}}
try{
 browser=await chromium.launch({headless:true,chromiumSandbox:true});context=await browser.newContext({viewport:{width:1360,height:1000},serviceWorkers:'block'});await context.tracing.start({screenshots:true,snapshots:true,sources:true});
 await context.route('**/*',async route=>{const u=new URL(route.request().url());if(u.origin!=='http://localhost'||route.request().method()!=='GET')return route.abort();const r=await request(u.pathname);result.requests.push({path:u.pathname,status:r.status,sha256:hash(r.body)});await route.fulfill(r)});
 const page=await context.newPage();page.on('pageerror',e=>result.page_errors.push(String(e)));page.on('console',e=>{if(e.type()==='error')result.console_errors.push(e.text())});await page.goto('http://localhost/');await page.locator('article').last().waitFor();
 await test('FINAL-UI-01',async()=>{assert.equal(await page.locator('article').count(),5);for(const s of ['playerRun','enemyBasic','background','ground','projectile'])assert.match(await page.locator(`[data-slot="${s}"] h2`).textContent(),/APPROVED/)});
 await test('FINAL-UI-02',async()=>{const v=page.locator('video');assert.equal(await v.count(),2);for(const e of await v.all()){await e.evaluate(async video=>{video.muted=true;await video.play()});await page.waitForTimeout(180);assert(await e.evaluate(video=>video.videoWidth===320&&video.videoHeight===320&&video.currentTime>0));await e.evaluate(video=>video.pause())}});
 await test('FINAL-UI-03',async()=>{for(const s of ['playerRun','enemyBasic']){const im=page.locator(`[data-slot="${s}"] img`);await im.evaluate(async e=>{if(!e.complete)await new Promise((resolve,reject)=>{e.onload=resolve;e.onerror=reject})});assert(await im.evaluate(e=>e.naturalWidth===384&&e.naturalHeight>0));const animation=page.locator(`[data-slot="${s}"] .animation`);const before=await animation.evaluate(e=>e.style.backgroundPosition);await page.waitForTimeout(120);assert.notEqual(await animation.evaluate(e=>e.style.backgroundPosition),before)}});
 await test('FINAL-UI-04',async()=>{assert(await page.locator('#play').isVisible());assert.equal(await page.locator('#play').getAttribute('href'),'/play/');assert(await page.locator('#bind').isEnabled())});
 await test('FINAL-UI-05',async()=>{await page.locator('[data-slot="ground"] textarea').fill('仅检查输入，不提交任何修改');assert.match(await page.locator('[data-slot="ground"] textarea').inputValue(),/不提交/)});
 const shot=await page.screenshot({path:'/output/review-final.png',fullPage:true});result.screenshot={path:'review-final.png',sha256:hash(shot),bytes:shot.length};
 await test('FINAL-UI-06',async()=>{await page.goto('http://localhost/play/');await page.waitForFunction(()=>window.__OGF_PHASER_GAME__?.scene.keys.GameScene?.playerController?.sprite);assert.equal(await page.locator('canvas').count(),1);assert.match(await page.title(),/Frontier Run/)});
 await test('FINAL-UI-07',async()=>{const x=await page.evaluate(()=>window.__OGF_PHASER_GAME__.scene.keys.GameScene.playerController.sprite.x);await page.keyboard.down('d');await page.waitForTimeout(200);await page.keyboard.up('d');assert(await page.evaluate(before=>window.__OGF_PHASER_GAME__.scene.keys.GameScene.playerController.sprite.x>before+10,x));await page.screenshot({path:'/output/play-final.png'})});
 await test('FINAL-UI-08',async()=>{assert.equal(result.page_errors.length,0);assert.equal(result.console_errors.length,0);assert(result.requests.every(r=>r.status>=200&&r.status<300))});result.passed=true;
}catch(e){result.error=e.stack;result.passed=false}
finally{if(context)await context.tracing.stop({path:'/output/trace.zip'});if(browser)await browser.close();await fs.writeFile('/output/result.json',JSON.stringify(result,null,2))}
if(!result.passed)process.exitCode=1;
