import assert from 'node:assert/strict';
import {bodyInsideWorld} from './suite.mjs';

export async function playReviewSuite(page,cases,record,errors) {
  const state=()=>page.evaluate(()=>globalThis.__ogfRead());
  let ready=false;
  for(const spec of cases) {
    const item={...spec,status:'blocked',inputs:[],observations:[],started_at:new Date().toISOString()};
    try {
      if(spec.id==='RV01') {
        await page.waitForFunction(()=>globalThis.__ogfRead?.().ready,undefined,{timeout:2500});
        const s=await state();item.observations.push(s);
        assert.ok(s.player?.dynamic_body&&s.player.collide_world_bounds);
        assert.ok(s.text.includes('Slider test')&&Math.abs(s.player.x-240)<1&&Math.abs(s.player.y-180)<1);
        ready=true;
      } else {
        if(!ready)throw new Error('Initialization failed; input not executed');
        const before=await state(),duration=spec.id==='RV02'?250:4000;
        item.inputs.push({type:'keyboard',key:'ArrowRight',hold_ms:duration});
        await page.keyboard.down('ArrowRight');
        try{await page.waitForTimeout(duration);}finally{await page.keyboard.up('ArrowRight');}
        await page.waitForTimeout(80);const after=await state();item.observations.push(before,after);
        if(spec.id==='RV02') {
          await page.waitForTimeout(200);const idle=await state();item.observations.push(idle);
          assert.ok(after.player.x-before.player.x>30,'ArrowRight must move slider by more than 30 pixels');
          assert.ok(Math.abs(idle.player.x-after.player.x)<1&&Math.abs(idle.player.vx)<0.01,'Released slider must stop');
        } else {
          assert.ok(bodyInsideWorld(after.player),'Physical Body must remain inside world');
          assert.ok(after.player.body_bounds.right>=958,'Held ArrowRight must reach right boundary');
        }
      }
      assert.equal(errors.runtime.length,0);assert.equal(errors.console.length,0);item.status='passed';
    }catch(error){item.status=!ready&&spec.id!=='RV01'?'blocked':'failed';item.error=String(error.message).slice(0,1200);}
    item.finished_at=new Date().toISOString();record(item);
  }
}
