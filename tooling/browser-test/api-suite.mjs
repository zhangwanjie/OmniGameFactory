import assert from 'node:assert/strict';
import {bodyInsideWorld} from './suite.mjs';

export async function playApiSuite(page,cases,record,errors) {
  let ready=false;
  for(const spec of cases) {
    const item={...spec,status:'blocked',inputs:[],observations:[],started_at:new Date().toISOString()};
    try {
      if(spec.id==='API01') {
        await page.waitForFunction(()=>globalThis.__ogfRead?.().ready,undefined,{timeout:2500});
        const state=await page.evaluate(()=>globalThis.__ogfRead());item.observations.push(state);
        assert.ok(state.player?.body && state.player.dynamic_body && state.player.collide_world_bounds);
        assert.equal(errors.runtime.length,0);ready=true;
      } else {
        if(!ready)throw new Error('Scene initialization failed; input was not executed');
        const before=await page.evaluate(()=>globalThis.__ogfRead());
        const key=spec.id==='API03'?'ArrowLeft':'ArrowRight',ms=spec.id==='API04'?4500:300;
        item.inputs.push({type:'keyboard',key,hold_ms:ms});
        await page.keyboard.down(key);
        try{await page.waitForTimeout(ms);}finally{await page.keyboard.up(key);}
        await page.waitForTimeout(100);
        const after=await page.evaluate(()=>globalThis.__ogfRead());item.observations.push(before,after);
        if(spec.id==='API02')assert.ok(after.player.x-before.player.x>25);
        if(spec.id==='API03')assert.ok(before.player.x-after.player.x>25);
        if(spec.id==='API04') {assert.ok(bodyInsideWorld(after.player));assert.ok(after.player.body_bounds.right>=958);}
      }
      item.status='passed';
    } catch(error) {item.status=spec.id!=='API01'&&!ready?'blocked':'failed';item.error=String(error.message).slice(0,1200);}
    item.finished_at=new Date().toISOString();record(item);
  }
}
