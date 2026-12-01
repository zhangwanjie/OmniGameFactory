import assert from 'node:assert/strict';
import {bodyInsideWorld} from './suite.mjs';

export async function playAirSuite(page,cases,record,errors) {
  const state=()=>page.evaluate(()=>globalThis.__ogfRead());let ready=false;
  for(const spec of cases) {
    const item={...spec,status:'blocked',inputs:[],observations:[],started_at:new Date().toISOString()};
    try {
      if(spec.id==='AIR01') {
        await page.waitForFunction(()=>globalThis.__ogfRead?.().ready,undefined,{timeout:2500});
        const s=await state();item.observations.push(s);
        assert.ok(s.player?.active&&s.player.dynamic_body&&s.player.collide_world_bounds);
        assert.ok(Math.abs(s.player.x-160)<1&&Math.abs(s.player.y-220)<1);
        assert.equal(s.player.width,36);assert.equal(s.player.height,20);assert.ok(s.text.includes('Flight deck'));ready=true;
      } else {
        if(!ready)throw new Error('Flight initialization failed; input not executed');
        const keys=spec.id==='AIR04'?['ArrowLeft','ArrowRight']:[spec.id==='AIR03'?'ArrowLeft':'ArrowRight'];
        const duration=spec.id==='AIR06'?4500:300;
        const before=await state();
        for(const key of keys){item.inputs.push({type:'keyboard',key,hold_ms:duration});await page.keyboard.down(key);}
        let held;
        try {
          if(spec.id==='AIR04'){await page.waitForTimeout(50);held=await state();}
          await page.waitForTimeout(duration);
          if(spec.id==='AIR04') {
            const end=await state();item.observations.push(held,end);
            assert.ok(Math.abs(end.player.x-held.player.x)<1&&Math.abs(end.player.vx)<0.01);
          }
        }finally{for(const key of keys)await page.keyboard.up(key);}
        await page.waitForTimeout(80);const after=await state();
        if(spec.id!=='AIR04')item.observations.push(before,after);
        if(spec.id==='AIR02')assert.ok(after.player.x-before.player.x>30);
        if(spec.id==='AIR03')assert.ok(before.player.x-after.player.x>30);
        if(spec.id==='AIR05') {
          await page.waitForTimeout(250);const idle=await state();item.observations.push(idle);
          assert.ok(after.player.x-before.player.x>30&&Math.abs(idle.player.x-after.player.x)<1);
          assert.ok(Math.abs(idle.player.vx)<0.01&&Math.abs(idle.player.vy)<0.01);
        }
        if(spec.id==='AIR06') {
          assert.ok(bodyInsideWorld(after.player));assert.ok(after.player.body_bounds.right>=958);
          assert.ok(Math.abs(after.player.x-942)<=2);
        }
      }
      assert.equal(errors.runtime.length,0);assert.equal(errors.console.length,0);item.status='passed';
    }catch(error){item.status=!ready&&spec.id!=='AIR01'?'blocked':'failed';item.error=String(error.message).slice(0,1200);}
    item.finished_at=new Date().toISOString();record(item);
  }
}
