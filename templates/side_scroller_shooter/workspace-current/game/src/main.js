import Phaser from "phaser";
import BootScene from "./scenes/BootScene.js";
import GameScene from "./scenes/GameScene.js";
import gameConfig from "../config/game-config.json";

window.__OGF_BOOT_ERRORS__ = [];
window.__OGF_RUNTIME_ERRORS__ = [];

window.addEventListener("error", (event) => {
  window.__OGF_RUNTIME_ERRORS__.push({
    type: "error",
    message: String(event.message || "Unknown window error"),
    source: event.filename || null,
    line: Number(event.lineno || 0)
  });
});

window.addEventListener("unhandledrejection", (event) => {
  window.__OGF_RUNTIME_ERRORS__.push({
    type: "unhandledrejection",
    message: String(event.reason?.message || event.reason || "Unhandled rejection")
  });
});

const config = {
  type: Phaser.AUTO,
  parent: "game-root",
  width: gameConfig.viewport.width,
  height: gameConfig.viewport.height,
  backgroundColor: gameConfig.viewport.backgroundColor,
  scale: {
    mode: Phaser.Scale.FIT,
    autoCenter: Phaser.Scale.CENTER_BOTH
  },
  physics: {
    default: "arcade",
    arcade: {
      gravity: { y: gameConfig.world.gravityY },
      debug: false
    }
  },
  render: {
    antialias: true,
    pixelArt: false,
    roundPixels: true
  },
  scene: [BootScene, GameScene]
};

window.__OGF_PHASER_GAME__ = new Phaser.Game(config);
