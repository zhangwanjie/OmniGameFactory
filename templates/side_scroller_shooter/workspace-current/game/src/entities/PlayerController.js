import Phaser from "phaser";

export default class PlayerController {
  constructor(scene, config, textureKey, runAnimationKey = null) {
    this.scene = scene;
    this.config = config;
    this.runAnimationKey = runAnimationKey;
    this.facing = 1;
    this.lastShotAt = -Infinity;

    this.sprite = scene.physics.add.sprite(
      config.spawnX,
      config.spawnY,
      textureKey
    );

    this.sprite
      .setDisplaySize(config.displayWidth, config.displayHeight)
      .setCollideWorldBounds(true)
      .setBounce(0)
      .setDepth(10);

    this.sprite.body.setSize(
      Math.max(24, Math.round(config.displayWidth * 0.64)),
      Math.max(36, Math.round(config.displayHeight * 0.84))
    );
    this.sprite.body.setOffset(
      Math.round(config.displayWidth * 0.18),
      Math.round(config.displayHeight * 0.10)
    );

    this.keys = scene.input.keyboard.addKeys({
      left: Phaser.Input.Keyboard.KeyCodes.LEFT,
      a: Phaser.Input.Keyboard.KeyCodes.A,
      right: Phaser.Input.Keyboard.KeyCodes.RIGHT,
      d: Phaser.Input.Keyboard.KeyCodes.D,
      jump: Phaser.Input.Keyboard.KeyCodes.SPACE,
      w: Phaser.Input.Keyboard.KeyCodes.W,
      up: Phaser.Input.Keyboard.KeyCodes.UP,
      fire: Phaser.Input.Keyboard.KeyCodes.J,
      fireX: Phaser.Input.Keyboard.KeyCodes.X,
      fireK: Phaser.Input.Keyboard.KeyCodes.K,
      sprint: Phaser.Input.Keyboard.KeyCodes.SHIFT
    });
  }

  isGrounded() {
    const body = this.sprite.body;
    return Boolean(body && (body.blocked.down || body.touching.down));
  }

  update(time) {
    if (!this.sprite.active || this.scene.gameStatus !== "playing") return;

    const left = this.keys.left.isDown || this.keys.a.isDown;
    const right = this.keys.right.isDown || this.keys.d.isDown;
    const direction = (left ? -1 : 0) + (right ? 1 : 0);

    const sprinting = this.keys.sprint.isDown;
    const speed = sprinting ? this.config.speed * 1.5 : this.config.speed;
    this.sprite.setVelocityX(direction * speed);

    if (direction !== 0) {
      this.facing = direction;
      this.sprite.setFlipX(direction < 0);
    }

    const jumpPressed =
      Phaser.Input.Keyboard.JustDown(this.keys.jump) ||
      Phaser.Input.Keyboard.JustDown(this.keys.w) ||
      Phaser.Input.Keyboard.JustDown(this.keys.up);

    if (jumpPressed && this.isGrounded()) {
      this.sprite.setVelocityY(-this.config.jumpVelocity);
      this.scene.recordEvent("player_jump", {
        x: Math.round(this.sprite.x),
        y: Math.round(this.sprite.y)
      });
    }

    const fireDown =
      this.keys.fire.isDown ||
      this.keys.fireX.isDown ||
      this.keys.fireK.isDown;

    if (fireDown && time - this.lastShotAt >= this.config.fireCooldownMs) {
      this.lastShotAt = time;
      this.scene.fireProjectile(
        this.sprite.x + this.facing * 22,
        this.sprite.y - 2,
        this.facing
      );
    }

    if (this.runAnimationKey && this.scene.anims.exists(this.runAnimationKey)) {
      if (Math.abs(this.sprite.body.velocity.x) > 5 && this.isGrounded()) {
        this.sprite.anims.play(this.runAnimationKey, true);
      } else if (this.sprite.anims.isPlaying) {
        this.sprite.anims.stop();
        this.sprite.setFrame(0);
      }
    }
  }

  getSnapshot() {
    return {
      x: Number(this.sprite.x.toFixed(2)),
      y: Number(this.sprite.y.toFixed(2)),
      velocityX: Number(this.sprite.body.velocity.x.toFixed(2)),
      velocityY: Number(this.sprite.body.velocity.y.toFixed(2)),
      health: this.scene.playerHealth,
      maxHealth: this.config.maxHealth,
      facing: this.facing,
      grounded: this.isGrounded(),
      active: this.sprite.active
    };
  }
}
