import assert from 'node:assert/strict';
import {bodyInsideWorld} from './suite.mjs';

export async function playBodySuite(page,cases,record,errors) {
  let ready=false;
  const state=()=>page.evaluate(()=>globalThis.__ogfRead());
  for(const spec of cases) {
    const item={...spec,status:'blocked',inputs:[],observations:[],started_at:new Date().toISOString()};
    try {
      if(spec.id==='BODY01') {
        await page.waitForFunction(()=>globalThis.__ogfRead?.().ready,undefined,{timeout:2500});
        const s=await state();item.observations.push(s);
        assert.ok(s.player?.active&&s.player.dynamic_body&&s.player.collide_world_bounds);
        assert.equal(s.player.width,36);assert.ok(Math.abs(s.player.x-320)<1&&Math.abs(s.player.y-240)<1);
        assert.ok(s.text.includes('Orb laboratory'));ready=true;
      } else {
        if(!ready)throw new Error('Orb initialization failed; no input executed');
        const before=await state();
        const keys=spec.id==='BODY06'?['ArrowLeft','ArrowRight']:
          [({'BODY03':'ArrowLeft','BODY04':'ArrowUp','BODY05':'ArrowDown'})[spec.id]??'ArrowRight'];
        const duration=spec.id==='BODY08'?4500:250;
        for(const key of keys){item.inputs.push({type:'keyboard',key,hold_ms:duration});await page.keyboard.down(key);}
        try{await page.waitForTimeout(duration);}finally{for(const key of keys)await page.keyboard.up(key);}
        await page.waitForTimeout(80);
        const after=await state();item.observations.push(before,after);
        const dx=after.player.x-before.player.x,dy=after.player.y-before.player.y;
        if(spec.id==='BODY02')assert.ok(dx>30);
        if(spec.id==='BODY03')assert.ok(dx< -30);
        if(spec.id==='BODY04')assert.ok(dy< -30);
        if(spec.id==='BODY05')assert.ok(dy>30);
        if(spec.id==='BODY06')assert.ok(Math.abs(dx)<2&&Math.abs(after.player.vx)<0.01);
        if(spec.id==='BODY07') {
          await page.waitForTimeout(300);const idle=await state();item.observations.push(idle);
          assert.ok(Math.abs(dx)>30&&Math.abs(idle.player.x-after.player.x)<1);
          assert.ok(Math.abs(idle.player.vx)<0.01&&Math.abs(idle.player.vy)<0.01);
        }
        if(spec.id==='BODY08'){assert.ok(bodyInsideWorld(after.player));assert.ok(after.player.body_bounds.right>=958);}
      }
      assert.equal(errors.runtime.length,0);assert.equal(errors.console.length,0);
      item.status='passed';
    }catch(error){item.status=!ready&&spec.id!=='BODY01'?'blocked':'failed';item.error=String(error.message).slice(0,1200);}
    item.finished_at=new Date().toISOString();record(item);
  }
}
