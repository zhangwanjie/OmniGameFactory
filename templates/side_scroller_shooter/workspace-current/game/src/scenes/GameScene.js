import Phaser from "phaser";
import gameConfig from "../../config/game-config.json";
import assetManifest from "../../config/asset-manifest.json";
import PlayerController from "../entities/PlayerController.js";

export default class GameScene extends Phaser.Scene {
  constructor() {
    super({ key: "GameScene" });
    this.gameStatus = "booting";
    this.eventLog = [];
    this.score = 0;
    this.playerHealth = 0;
    this.lastDamageAt = -Infinity;
  }

  create() {
    const { viewport, world, player } = gameConfig;
    this.gameStatus = "playing";
    this.score = 0;
    this.playerHealth = player.maxHealth;
    this.lastDamageAt = -Infinity;
    this.physics.world.resume();
    this.physics.world.setBounds(0, 0, world.width, viewport.height);
    this.cameras.main.setBounds(0, 0, world.width, viewport.height);

    this.createFallbackTextures();
    this.createBackdrop();
    this.createLevelGeometry();
    this.createAnimations();

    this.enemies = this.physics.add.group();
    this.projectiles = this.physics.add.group();
    this.spawnEnemies();

    const playerTexture = this.resolveTexture("playerRun", "ogf-player");
    const runAnimationKey = this.hasPlayerRunAnimation() ? "ogf-player-run" : null;
    this.playerController = new PlayerController(this, player, playerTexture, runAnimationKey);

    this.physics.add.collider(this.playerController.sprite, this.ground);
    this.physics.add.collider(this.playerController.sprite, this.platforms);
    this.physics.add.collider(this.enemies, this.ground);
    this.physics.add.collider(this.enemies, this.platforms);
    this.physics.add.overlap(
      this.projectiles,
      this.enemies,
      this.handleProjectileEnemy,
      undefined,
      this
    );
    this.physics.add.overlap(
      this.playerController.sprite,
      this.enemies,
      this.handlePlayerEnemyContact,
      undefined,
      this
    );

    this.cameras.main.startFollow(this.playerController.sprite, true, 0.08, 0.08);
    this.createHud();
    this.createExitMarker();

    this.restartKey = this.input.keyboard.addKey(Phaser.Input.Keyboard.KeyCodes.R);
    this.registerTestHooks();
    this.recordEvent("game_started", {
      templateId: "side_scroller_shooter",
      enemyCount: this.getActiveEnemies().length
    });
    this.refreshHud();

    this.events.once(Phaser.Scenes.Events.SHUTDOWN, this.cleanupTestHooks, this);
  }

  update(time) {
    if (this.gameStatus !== "playing") {
      if (this.restartKey && Phaser.Input.Keyboard.JustDown(this.restartKey)) {
        this.scene.restart();
      }
      return;
    }

    this.playerController.update(time);
    this.updateEnemyMovement();
    this.updateProjectiles();

    const player = this.playerController.sprite;
    if (player.y > gameConfig.viewport.height + 100) {
      this.finishGame("lost", "You fell out of the level");
    } else if (player.x >= gameConfig.world.exitX) {
      this.finishGame("won", "You reached the extraction point");
    }

    this.refreshHud();
  }

  createFallbackTextures() {
    this.makeTextureIfMissing("ogf-background", 960, 540, (g) => {
      g.fillStyle(0x101827, 1);
      g.fillRect(0, 0, 960, 540);
      g.fillStyle(0x1c2b43, 1);
      g.fillCircle(760, 110, 58);
      g.fillStyle(0x23334d, 1);
      g.fillCircle(760, 110, 42);
      g.fillStyle(0x9fb8d9, 0.7);
      for (let i = 0; i < 70; i += 1) {
        const x = (i * 137) % 950;
        const y = (i * 71) % 390;
        g.fillCircle(x, y, i % 5 === 0 ? 2 : 1);
      }
      g.fillStyle(0x17263a, 1);
      g.fillTriangle(0, 460, 260, 290, 520, 460);
      g.fillTriangle(340, 460, 650, 260, 960, 460);
    });

    this.makeTextureIfMissing("ogf-ground", 64, 64, (g) => {
      g.fillStyle(0x263b45, 1);
      g.fillRect(0, 0, 64, 64);
      g.fillStyle(0x52745d, 1);
      g.fillRect(0, 0, 64, 8);
      g.fillStyle(0x344f4d, 1);
      g.fillRect(0, 12, 64, 4);
      g.fillStyle(0x182b35, 1);
      g.fillRect(8, 28, 10, 4);
      g.fillRect(38, 45, 16, 4);
    });

    this.makeTextureIfMissing("ogf-player", 48, 60, (g) => {
      g.fillStyle(0x1e293b, 1);
      g.fillRoundedRect(10, 19, 28, 34, 7);
      g.fillStyle(0x60a5fa, 1);
      g.fillRoundedRect(12, 22, 24, 27, 5);
      g.fillStyle(0xf2c9a5, 1);
      g.fillCircle(24, 13, 10);
      g.fillStyle(0x172033, 1);
      g.fillRect(13, 52, 9, 7);
      g.fillRect(27, 52, 9, 7);
      g.fillStyle(0xf8fafc, 1);
      g.fillRect(31, 27, 11, 5);
    });

    this.makeTextureIfMissing("ogf-enemy", 48, 48, (g) => {
      g.fillStyle(0x7f1d1d, 1);
      g.fillRoundedRect(5, 7, 38, 35, 8);
      g.fillStyle(0xef4444, 1);
      g.fillRoundedRect(9, 11, 30, 27, 6);
      g.fillStyle(0xfef2f2, 1);
      g.fillCircle(18, 21, 4);
      g.fillCircle(31, 21, 4);
      g.fillStyle(0x450a0a, 1);
      g.fillRect(17, 31, 15, 3);
    });

    this.makeTextureIfMissing("ogf-projectile", 18, 10, (g) => {
      g.fillStyle(0xfbbf24, 1);
      g.fillRoundedRect(1, 1, 16, 8, 4);
      g.fillStyle(0xffffff, 0.8);
      g.fillCircle(5, 5, 2);
    });
  }

  makeTextureIfMissing(key, width, height, draw) {
    if (this.textures.exists(key)) return;
    const graphics = this.make.graphics({ x: 0, y: 0, add: false });
    draw(graphics);
    graphics.generateTexture(key, width, height);
    graphics.destroy();
  }

  resolveTexture(slot, fallbackKey) {
    const entry = assetManifest.assets?.[slot];
    const key = entry?.key || `asset-${slot}`;
    if (entry?.path && this.textures.exists(key)) return key;
    return fallbackKey;
  }

  createBackdrop() {
    const { width, height } = gameConfig.viewport;
    const worldWidth = gameConfig.world.width;
    const backgroundEntry = assetManifest.assets?.background;
    const backgroundKey = this.resolveTexture("background", "ogf-background");

    if (backgroundEntry?.path && this.textures.exists(backgroundKey)) {
      this.add.image(worldWidth / 2, height / 2, backgroundKey)
        .setDisplaySize(worldWidth, height)
        .setDepth(0);
    } else {
      this.add.tileSprite(worldWidth / 2, height / 2, worldWidth, height, backgroundKey)
        .setDepth(0);
    }

    const groundY = gameConfig.world.groundY;
    const groundTexture = this.resolveTexture("ground", "ogf-ground");
    this.add.tileSprite(
      worldWidth / 2,
      groundY + (height - groundY) / 2,
      worldWidth,
      height - groundY,
      groundTexture
    ).setDepth(1);
  }

  createLevelGeometry() {
    const { width, height } = gameConfig.viewport;
    const { width: worldWidth, groundY } = gameConfig.world;

    this.ground = this.physics.add.staticGroup();
    const groundBody = this.add.rectangle(
      worldWidth / 2,
      groundY + (height - groundY) / 2,
      worldWidth,
      height - groundY,
      0xffffff,
      0
    );
    this.physics.add.existing(groundBody, true);
    this.ground.add(groundBody);

    this.platforms = this.physics.add.staticGroup();
    const groundTexture = this.resolveTexture("ground", "ogf-ground");

    for (const platform of gameConfig.level.platforms) {
      const centerX = platform.x + platform.width / 2;
      const centerY = platform.y + platform.height / 2;
      const body = this.add.rectangle(
        centerX,
        centerY,
        platform.width,
        platform.height,
        0xffffff,
        0
      );
      this.physics.add.existing(body, true);
      this.platforms.add(body);

      this.add.tileSprite(
        centerX,
        centerY,
        platform.width,
        platform.height,
        groundTexture
      ).setDepth(2);
    }
  }

  createAnimations() {
    const enemyEntry = assetManifest.assets?.enemyBasic;
    this.enemyAssetMode = enemyEntry?.type === "spritesheet" ? "RUN_SPRITESHEET_MODE" : "STATIC_COMPATIBILITY_MODE";
    if (enemyEntry?.type === "spritesheet" && !this.anims.exists("enemyBasicRun")) {
      const run = enemyEntry.animations.run;
      this.anims.create({key:"enemyBasicRun",frames:this.anims.generateFrameNumbers(enemyEntry.key,{start:run.start,end:run.end}),frameRate:run.frameRate,repeat:run.repeat});
    }
    this.recordEvent("enemy_asset_mode", {mode:this.enemyAssetMode, formalAssetValidated:false});
    const entry = assetManifest.assets?.playerRun;
    if (!entry || entry.type !== "spritesheet" || !entry.animations?.run) return;

    const textureKey = entry.key || "asset-playerRun";
    if (!this.textures.exists(textureKey) || this.anims.exists("ogf-player-run")) return;

    const run = entry.animations.run;
    const start = Number.isInteger(run.start) ? run.start : 0;
    const end = Number.isInteger(run.end) ? run.end : Math.max(0, (entry.frameCount || 1) - 1);

    this.anims.create({
      key: "ogf-player-run",
      frames: this.anims.generateFrameNumbers(textureKey, { start, end }),
      frameRate: Number.isFinite(run.frameRate) ? run.frameRate : 10,
      repeat: -1
    });
  }

  hasPlayerRunAnimation() {
    return this.anims.exists("ogf-player-run");
  }

  spawnEnemies() {
    const enemyTexture = this.resolveTexture("enemyBasic", "ogf-enemy");

    for (const config of gameConfig.enemies) {
      const enemy = this.physics.add.sprite(config.x, config.y, enemyTexture);
      enemy
        .setDisplaySize(46, 46)
        .setCollideWorldBounds(true)
        .setDepth(9);

      // Normalize only new sheet mode to the exact P334 world-space body.
      // P334's 48px texture was displayed at 46px. Frame size must not change collisions.
      const e = assetManifest.assets?.enemyBasic;
      const ratioX = e?.type === "spritesheet" ? e.frameWidth / 48 : 1;
      const ratioY = e?.type === "spritesheet" ? e.frameHeight / 48 : 1;
      enemy.body.setSize(34 * ratioX, 38 * ratioY);
      enemy.body.setOffset(6 * ratioX, 7 * ratioY);
      enemy.setData("enemyId", config.id);
      enemy.setData("archetype", config.archetype);
      enemy.setData("health", config.health);
      enemy.setData("speed", config.speed);
      enemy.setData("contactDamage", config.contactDamage);
      enemy.setData("score", config.score);
      this.enemies.add(enemy);

      this.recordEvent("enemy_spawned", {
        enemyId: config.id,
        archetype: config.archetype,
        x: config.x,
        y: config.y
      });
    }
  }

  createHud() {
    this.hudText = this.add.text(22, 18, "", {
      fontFamily: "Arial, sans-serif",
      fontSize: "20px",
      color: "#f8fafc",
      stroke: "#0b1220",
      strokeThickness: 4
    }).setScrollFactor(0).setDepth(1000);

    this.helpText = this.add.text(
      22,
      48,
      "MOVE  A/D or ←/→     JUMP  SPACE     SHOOT  J / X / K",
      {
        fontFamily: "Arial, sans-serif",
        fontSize: "12px",
        color: "#cbd5e1",
        stroke: "#0b1220",
        strokeThickness: 3
      }
    ).setScrollFactor(0).setDepth(1000);
  }

  createExitMarker() {
    const x = gameConfig.world.exitX;
    const y = gameConfig.world.groundY;
    this.add.rectangle(x, y - 34, 8, 68, 0xfacc15, 1).setDepth(3);
    this.add.text(x - 34, y - 72, "EXIT", {
      fontFamily: "Arial, sans-serif",
      fontSize: "14px",
      bold: true,
      color: "#fde68a",
      stroke: "#111827",
      strokeThickness: 3
    }).setDepth(3);
  }

  fireProjectile(x, y, direction) {
    if (this.gameStatus !== "playing") return;

    const texture = this.resolveTexture("projectile", "ogf-projectile");
    const projectile = this.physics.add.image(x, y, texture);
    projectile.setDepth(8);
    this.projectiles.add(projectile);
    projectile.setVelocityX(direction * gameConfig.player.projectileSpeed);
    projectile.body.setAllowGravity(false);
    projectile.body.setSize(14, 8);
    projectile.setData("damage", gameConfig.player.projectileDamage);

    this.recordEvent("player_shot", {
      x: Math.round(x),
      y: Math.round(y),
      direction
    });
}

  updateEnemyMovement() {
    const playerX = this.playerController.sprite.x;

    for (const enemy of this.getActiveEnemies()) {
      const dx = playerX - enemy.x;
      const distance = Math.abs(dx);

      if (distance < 620 && distance > 42) {
        const direction = Math.sign(dx);
        enemy.setVelocityX(direction * enemy.getData("speed"));
        enemy.setFlipX(direction < 0);
        if (this.enemyAssetMode === "RUN_SPRITESHEET_MODE") enemy.anims.play("enemyBasicRun", true);
      } else {
        enemy.setVelocityX(0);
        if (this.enemyAssetMode === "RUN_SPRITESHEET_MODE") enemy.anims.stop();
      }
    }
  }

  updateProjectiles() {
    for (const projectile of this.projectiles.getChildren()) {
      if (
        !projectile.active ||
        projectile.x < -40 ||
        projectile.x > gameConfig.world.width + 40
      ) {
        projectile.destroy();
      }
    }
  }

  handleProjectileEnemy(projectile, enemy) {
    if (!projectile.active || !enemy.active || this.gameStatus !== "playing") return;

    const damage = projectile.getData("damage") || 1;
    const nextHealth = enemy.getData("health") - damage;
    enemy.setData("health", nextHealth);
    projectile.destroy();

    this.recordEvent("enemy_hit", {
      enemyId: enemy.getData("enemyId"),
      damage,
      remainingHealth: Math.max(0, nextHealth)
    });

    if (nextHealth <= 0) {
      const enemyId = enemy.getData("enemyId");
      this.score += enemy.getData("score") || 0;
      enemy.anims.stop();
      enemy.destroy();
      this.recordEvent("enemy_defeated", {
        enemyId,
        score: this.score
      });
    }
  }

  handlePlayerEnemyContact(_playerSprite, enemy) {
    if (!enemy.active || this.gameStatus !== "playing") return;

    const now = this.time.now;
    if (now - this.lastDamageAt < gameConfig.player.invulnerabilityMs) return;

    this.lastDamageAt = now;
    const damage = enemy.getData("contactDamage") || 1;
    this.playerHealth = Math.max(0, this.playerHealth - damage);

    this.playerController.sprite.setTint(0xfca5a5);
    this.time.delayedCall(160, () => {
      if (this.playerController?.sprite?.active) {
        this.playerController.sprite.clearTint();
      }
    });

    this.recordEvent("player_damaged", {
      damage,
      health: this.playerHealth,
      sourceEnemyId: enemy.getData("enemyId")
    });

    if (this.playerHealth <= 0) {
      this.finishGame("lost", "Your health reached zero");
    }
  }

  finishGame(status, reason) {
    if (this.gameStatus !== "playing") return;
    this.gameStatus = status;
    this.physics.world.pause();
    for (const enemy of this.getActiveEnemies()) enemy.anims.stop();

    this.recordEvent(status === "won" ? "game_won" : "game_lost", {
      reason,
      score: this.score,
      health: this.playerHealth
    });

    const { width, height } = gameConfig.viewport;
    this.add.rectangle(width / 2, height / 2, 500, 190, 0x020617, 0.92)
      .setScrollFactor(0)
      .setDepth(1100);

    this.add.text(
      width / 2,
      height / 2 - 34,
      status === "won" ? "MISSION COMPLETE" : "MISSION FAILED",
      {
        fontFamily: "Arial, sans-serif",
        fontSize: "32px",
        bold: true,
        color: status === "won" ? "#86efac" : "#fca5a5"
      }
    ).setOrigin(0.5).setScrollFactor(0).setDepth(1101);

    this.add.text(
      width / 2,
      height / 2 + 16,
      `${reason}\nScore: ${this.score}     Press R to restart`,
      {
        fontFamily: "Arial, sans-serif",
        fontSize: "16px",
        align: "center",
        color: "#e2e8f0",
        lineSpacing: 8
      }
    ).setOrigin(0.5).setScrollFactor(0).setDepth(1101);
  }

  refreshHud() {
    if (!this.hudText || !this.playerController) return;
    const remaining = this.getActiveEnemies().length;
    this.hudText.setText(
      `HP ${this.playerHealth}/${gameConfig.player.maxHealth}     SCORE ${this.score}     ENEMIES ${remaining}`
    );
  }

  getActiveEnemies() {
    return this.enemies ? this.enemies.getChildren().filter((enemy) => enemy.active) : [];
  }

  recordEvent(type, details = {}) {
    this.eventLog.push({
      index: this.eventLog.length + 1,
      type,
      atMs: Math.round(this.time?.now || 0),
      details
    });

    if (this.eventLog.length > 120) this.eventLog.shift();
  }

  getSnapshot() {
    return {
      templateId: "side_scroller_shooter",
      templateVersion: "0.1.2+m3r12b.candidate",
      enemyAssetMode: this.enemyAssetMode,
      gameStatus: this.gameStatus,
      score: this.score,
      player: this.playerController ? this.playerController.getSnapshot() : null,
      enemiesAlive: this.getActiveEnemies().length,
      projectilesAlive: this.projectiles
        ? this.projectiles.getChildren().filter((item) => item.active).length
        : 0,
      exitX: gameConfig.world.exitX,
      bootErrors: [...(window.__OGF_BOOT_ERRORS__ || [])],
      runtimeErrors: [...(window.__OGF_RUNTIME_ERRORS__ || [])]
    };
  }

  registerTestHooks() {
    const testEnabled = new URLSearchParams(window.location.search).get("ogf_test") === "1";
    if (!testEnabled) return;

    const hooks = Object.freeze({
      contractVersion: "1.0.0",
      templateId: "side_scroller_shooter",
      getSnapshot: () => this.getSnapshot(),
      getEvents: () => this.eventLog.map((event) => ({
        ...event,
        details: { ...event.details }
      }))
    });

    this.testHookRef = hooks;
    Object.defineProperty(window, "__OGF_GAME__", {
      configurable: true,
      enumerable: false,
      writable: false,
      value: hooks
    });
  }

  cleanupTestHooks() {
    if (window.__OGF_GAME__ === this.testHookRef) {
      delete window.__OGF_GAME__;
    }
  }
}
