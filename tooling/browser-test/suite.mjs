import assert from 'node:assert/strict';

export function bodyInsideWorld(player) {
  const b=player?.body_bounds;
  return !!b && ['left','right','top','bottom','width','height'].every(k=>Number.isFinite(b[k]))
    && b.width>0 && b.height>0 && b.left>=-1 && b.top>=-1 && b.right<=961 && b.bottom<=641;
}

export async function playSuite(page, cases, record, errors, requests) {
  const read = () => page.evaluate(() => globalThis.__ogfRead?.() ?? {});
  const delay = ms => page.waitForTimeout(ms);
  let ready = false;
  const done = new Map();
  const run = async (id, fn, needsReady = true, requires = []) => {
    const spec = cases.find(c => c.id === id);
    const item = { ...spec, status: 'blocked', inputs: [], observations: [], started_at: new Date().toISOString() };
    if ((!needsReady || ready) && requires.every(key => done.get(key) === 'passed')) {
      try { await fn(item); item.status = 'passed'; }
      catch (error) { item.status = 'failed'; item.error = String(error.message).slice(0, 1200); }
    } else item.error = 'Required scene or preceding interaction did not pass; no success inferred';
    item.finished_at = new Date().toISOString();
    done.set(id, item.status);
    record(item);
  };
  const key = async (item, name, ms) => {
    item.inputs.push({ type: 'keyboard', key: name, hold_ms: ms });
    await page.keyboard.down(name);
    try { await delay(ms); } finally { await page.keyboard.up(name); }
    await delay(80);
  };
  const setup = async (item, x, y) => {
    item.inputs.push({ type: 'setup_body_position', x, y, freeze_patrols: true });
    await page.evaluate(value => globalThis.__ogfSetup(value), { x, y });
    await delay(40);
  };
  const state = async item => { const value = await read(); item.observations.push(value); return value; };
  const enter = async (item, target, count) => {
    assert.ok(target && Number.isFinite(target.x) && Number.isFinite(target.y), 'Target entity missing');
    await setup(item, Math.max(45, target.x - 60), target.y);
    // Approach through actual key events; never invoke collection/win/damage callbacks.
    await key(item, 'ArrowRight', 700);
    const actual = await state(item);
    if (count !== undefined) assert.equal(actual.collected, count, 'Collected count after physical approach');
    return actual;
  };

  await run('BOOT01', async item => { assert.equal(await page.locator('#game-root').count(), 1); item.observations.push({ document: page.url() }); }, false);
  await run('BOOT02', async item => { assert.equal((await state(item)).engine, '3.90.0'); }, false);
  await run('BOOT03', async item => {
    const canvas = page.locator('#game-root canvas');
    assert.equal(await canvas.count(), 1); assert.ok(await canvas.isVisible());
    assert.deepEqual(await canvas.evaluate(c => [c.width, c.height]), [960, 640]);
    item.observations.push({ canvas: await canvas.boundingBox() });
  }, false);
  await run('BOOT04', async item => {
    await page.waitForFunction(() => globalThis.__ogfRead?.().ready, undefined, { timeout: 2500 });
    const value = await state(item); assert.ok(value.ready); assert.equal(errors.runtime.length, 0);
    ready = true;
  }, false);
  await run('VIEW01', async item => {
    const colors = await page.locator('canvas').evaluate(c => {
      const data = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
      const colors = new Set(); for (let i = 0; i < data.length; i += 64) colors.add(`${data[i]},${data[i+1]},${data[i+2]}`);
      return colors.size;
    }); item.observations.push({ sampled_colors: colors }); assert.ok(colors >= 5, 'Game canvas must have visible varied content');
  });
  await run('VIEW02', async item => {
    await page.setViewportSize({ width: 390, height: 844 }); await delay(200);
    const metrics = await page.evaluate(() => ({ width: innerWidth, document: document.documentElement.scrollWidth,
      canvas: document.querySelector('canvas').getBoundingClientRect().width }));
    item.observations.push(metrics); assert.ok(metrics.document <= metrics.width + 1); assert.ok(metrics.canvas > 100 && metrics.canvas <= 390);
    await page.setViewportSize({ width: 1100, height: 900 }); await delay(100);
  }, false);
  await run('STATE01', async item => { const v = await state(item); assert.ok(v.player?.active && v.player.body); });
  await run('STATE02', async item => { const v = await state(item); assert.equal(v.health, 3); assert.equal(v.collected, 0); assert.match(v.text, /0\s*\/\s*3/); assert.match(v.text, /(?:health|生命|血量)\s*[:：]?\s*3/i); });
  await run('STATE03', async item => { const v = await state(item); assert.equal(v.cells.length, 3); assert.equal(new Set(v.cells.map(c => `${c.x},${c.y}`)).size, 3); });
  await run('STATE04', async item => { const a = await state(item); assert.equal(a.patrols.length, 2); await delay(350); const b = await state(item); assert.ok(b.patrols.every((p, i) => Math.hypot(p.x-a.patrols[i].x, p.y-a.patrols[i].y)>2)); });
  for (const [id, name, axis, sign] of [['MOVE01','ArrowRight','x',1],['MOVE02','ArrowLeft','x',-1],['MOVE03','ArrowUp','y',-1],['MOVE04','ArrowDown','y',1]]) {
    await run(id, async item => { await setup(item, 480, 320); const a = await state(item); await key(item, name, 350); const b = await state(item); assert.ok((b.player[axis]-a.player[axis])*sign>10); });
  }
  await run('MOVE05', async item => {
    for (const [name, axis, sign] of [['d','x',1],['a','x',-1],['w','y',-1],['s','y',1]]) {
      await setup(item, 480, 320); const a = await state(item); await key(item, name, 250); const b = await state(item); assert.ok((b.player[axis]-a.player[axis])*sign>8);
    }
  });
  await run('MOVE06', async item => { await setup(item, 480, 320); await key(item, 'ArrowRight', 250); const a = await state(item); await delay(250); const b = await state(item); assert.ok(Math.abs(b.player.x-a.player.x)<3); });
  await run('MOVE07', async item => {
    for (const [x,y,name] of [[25,320,'ArrowLeft'],[935,320,'ArrowRight'],[480,25,'ArrowUp'],[480,615,'ArrowDown']]) {
      await setup(item,x,y); await key(item,name,400); const v = await state(item); assert.ok(bodyInsideWorld(v.player),'Actual physics body must remain inside world bounds, regardless of display origin');
    }
  });
  await run('PLAY01', async item => { const v = await state(item); const actual = await enter(item,v.exit); assert.equal(actual.collected,0); assert.equal(actual.locked,true); assert.equal(actual.won,false); });
  let firstCell;
  await run('PLAY02', async item => { const v = await state(item); firstCell=v.cells[0]; const actual=await enter(item,firstCell,1); assert.equal(actual.cells.length,2); assert.match(actual.text,/1\s*\/\s*3/); });
  await run('PLAY03', async item => { const v=await enter(item,firstCell,1); assert.equal(v.cells.length,2); }, true, ['PLAY02']);
  await run('PLAY04', async item => {
    let v=await state(item); for (const count of [2,3]) { v=await enter(item,v.cells[0],count); }
    assert.equal(v.cells.length,0); assert.equal(v.locked,false);
  }, true, ['PLAY02','PLAY03']);
  await run('PLAY05', async item => { const v=await state(item); const actual=await enter(item,v.exit); assert.ok(actual.won); assert.match(actual.text,/(?:win|胜利)/i); }, true, ['PLAY04']);
  const restarted = async item => {
    item.inputs.push({type:'keyboard',key:'r',action:'press'}); await page.keyboard.press('r'); await delay(350);
    const v=await state(item); assert.equal(v.health,3); assert.equal(v.collected,0); assert.equal(v.cells.length,3); assert.equal(v.won,false); assert.equal(v.lost,false); assert.equal(v.locked,true);
  };
  await run('PLAY06', restarted, true, ['PLAY05']);
  let contactHealth;
  await run('PLAY07', async item => {
    const v=await state(item); assert.equal(v.health,3); assert.ok(v.patrols.length);
    const actual=await enter(item,v.patrols[0]); assert.equal(actual.health,2); assert.match(actual.text,/(?:health|生命|血量)\s*[:：]?\s*2/i); contactHealth=actual.health;
  }, true, ['PLAY06']);
  await run('PLAY08', async item => { await delay(100); const v=await state(item); assert.equal(v.health,contactHealth); }, true, ['PLAY07']);
  await run('PLAY09', async item => {
    for (let i=0;i<2;i++) { await delay(1100); const v=await state(item); await enter(item,v.patrols[0]); }
    const v=await state(item); assert.ok(v.health<=0); assert.ok(v.lost); assert.match(v.text,/(?:game over|lose|失败)/i);
  }, true, ['PLAY08']);
  await run('PLAY10', restarted, true, ['PLAY09']);
  await run('ERROR01', async item => { item.observations.push(errors); assert.equal(errors.runtime.length,0); assert.equal(errors.console.length,0); }, false);
  await run('ERROR02', async item => { item.observations.push(requests); assert.equal(requests.blocked.length,0); assert.equal(requests.failed.length,0); }, false);
}
