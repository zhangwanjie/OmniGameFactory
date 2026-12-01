// Installed before either trusted engine or generated scene is loaded.
// All observations come from actual Phaser bodies, child text and render frames.
export function observe() {
  let phaser, game;
  Object.defineProperty(globalThis, 'Phaser', { configurable: true,
    get: () => phaser,
    set(value) {
      phaser = value;
      const Original = value.Game;
      value.Game = new Proxy(Original, { construct(target, args) {
        game = Reflect.construct(target, args, target);
        return game;
      } });
    },
  });
  const scene = () => game?.scene?.keys?.GameScene;
  const objects = value => Array.isArray(value) ? value : (value?.getChildren?.() ?? []);
  const live = value => objects(value).filter(item => item?.active && item.body?.enable);
  const point = value => value ? { x: value.x, y: value.y, active: !!value.active,
    body: !!value.body?.enable, dynamic_body: !!phaser && value.body instanceof phaser.Physics.Arcade.Body,
    collide_world_bounds: value.body?.collideWorldBounds, width: value.displayWidth, height: value.displayHeight,
    vx: value.body?.velocity?.x, vy: value.body?.velocity?.y,
    body_bounds:value.body ? {left:value.body.left,right:value.body.right,top:value.body.top,bottom:value.body.bottom,
      width:value.body.width,height:value.body.height} : null } : null;
  const text = () => (scene()?.children?.list ?? []).filter(item => item.type === 'Text').map(item => item.text).join(' | ').slice(0, 4000);
  Object.defineProperty(globalThis, '__ogfRead', { value: () => {
    const s = scene();
    return { engine: phaser?.VERSION, ready: !!s && s.sys.settings.status === phaser.Scenes.RUNNING,
      frame: game?.loop?.frame, player: point(s?.player), health: s?.health,
      collected: s?.collectedCells, locked: s?.exitLocked, won: !!s?.won, lost: !!s?.gameOver,
      cells: live(s?.cells).map(point), patrols: live(s?.patrols).map(point), exit: point(s?.exit), text: text() };
  } });
  // Explicit test setup only: it never calls game callbacks or writes counters,
  // health, win/loss flags or test outcomes. Subsequent interactions use keys.
  Object.defineProperty(globalThis, '__ogfSetup', { value: ({ x, y, freezePatrols = true }) => {
    const s = scene();
    if (!s?.player?.body) throw new Error('Player body missing');
    s.player.body.reset(x, y);
    s.player.body.setVelocity(0, 0);
    if (freezePatrols) for (const p of live(s.patrols)) p.body.setVelocity(0, 0);
  } });
}
