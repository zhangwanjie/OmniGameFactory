import Phaser from "phaser";
import assetManifest from "../../config/asset-manifest.json";

export default class BootScene extends Phaser.Scene {
  constructor() {
    super({ key: "BootScene" });
  }

  preload() {
    window.__OGF_BOOT_ERRORS__ = Array.isArray(window.__OGF_BOOT_ERRORS__)
      ? window.__OGF_BOOT_ERRORS__
      : [];

    this.load.on("loaderror", (file) => {
      window.__OGF_BOOT_ERRORS__.push({
        key: String(file?.key || ""),
        source: String(file?.src || "")
      });
    });

    const assets = assetManifest.assets || {};
    for (const [slot, asset] of Object.entries(assets)) {
      if (!asset || !asset.path) continue;

      const key = asset.key || `asset-${slot}`;
      if (asset.type === "spritesheet") {
        if (!Number.isInteger(asset.frameWidth) || !Number.isInteger(asset.frameHeight)) {
          window.__OGF_BOOT_ERRORS__.push({
            key,
            source: asset.path,
            reason: "spritesheet_missing_frame_dimensions"
          });
          continue;
        }

        this.load.spritesheet(key, asset.path, {
          frameWidth: asset.frameWidth,
          frameHeight: asset.frameHeight
        });
      } else if (asset.type === "image") {
        this.load.image(key, asset.path);
      } else {
        window.__OGF_BOOT_ERRORS__.push({
          key,
          source: asset.path,
          reason: "unsupported_asset_type"
        });
      }
    }
  }

  create() {
    this.scene.start("GameScene");
  }
}
