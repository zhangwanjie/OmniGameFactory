import Phaser from "phaser";
import assetManifest from "../../config/asset-manifest.json";

// Mirrors enemyBasic's versioned JSON Schema. Cross-field/image checks are additional.
export function validateEnemyEntry(e) {
  const fail = (reason) => { throw new Error("enemyBasic:" + reason); };
  const allowed = ["type", "key", "path", "frameWidth", "frameHeight", "frameCount", "scale", "animations", "sha256"];
  if (!e || typeof e !== "object" || Array.isArray(e) || Object.keys(e).some(k => !allowed.includes(k))) fail("metadata");
  if (!["image", "spritesheet"].includes(e.type) || !/^[a-zA-Z0-9_-]{1,64}$/.test(e.key || "") ||
      !/^\/assets\/generated\/[a-zA-Z0-9_./-]+$/.test(e.path || "") || (e.path || "").includes("..")) fail("identity");
  if (e.type === "spritesheet" && !/^\/assets\/generated\/[a-zA-Z0-9_-]+(?:\/[a-zA-Z0-9_-]+)*\.png$/.test(e.path)) fail("sheet_path");
  if (e.sha256 !== undefined && !/^[0-9a-f]{64}$/.test(e.sha256)) fail("sha256");
  if (e.scale !== undefined && (!Number.isFinite(e.scale) || e.scale < 0.1 || e.scale > 4)) fail("scale");
  if (e.type === "image") return true; // Legacy static metadata is not interpreted as animation.
  for (const k of ["frameWidth", "frameHeight"]) {
    if ((e.type === "spritesheet" || e[k] !== undefined) && (!Number.isInteger(e[k]) || e[k] < 1 || e[k] > 2048)) fail(k);
  }
  if (e.type === "spritesheet" || e.frameCount !== undefined) {
    if (!Number.isInteger(e.frameCount) || e.frameCount < 2 || e.frameCount > 64) fail("frameCount");
  }
  if (e.type === "spritesheet" && !e.sha256) fail("sha256_required");
  if (e.type === "spritesheet" || e.animations !== undefined) {
    const a = e.animations, run = a?.run;
    if (!a || Array.isArray(a) || Object.keys(a).length !== 1 || !run || Array.isArray(run) ||
        Object.keys(run).sort().join() !== "end,frameRate,repeat,start") fail("animations");
    if (!Number.isInteger(run.start) || !Number.isInteger(run.end) || run.start < 0 || run.start >= run.end ||
        run.end > 63 || !Number.isFinite(run.frameRate) || run.frameRate <= 0 || run.frameRate > 60 || run.repeat !== -1) fail("run");
    if (e.type === "spritesheet" && run.end >= e.frameCount) fail("run_range");
  }
  return true;
}

export function validateEnemyPixels(e, width, height) {
  validateEnemyEntry(e);
  if (width < 1 || height < 1 || width > 8192 || height > 8192 || width * height > 16777216) throw new Error("enemyBasic:image_size");
  if (e.type === "spritesheet" && (width % e.frameWidth || height % e.frameHeight ||
      e.frameCount > (width / e.frameWidth) * (height / e.frameHeight))) throw new Error("enemyBasic:frame_capacity");
}

export default class BootScene extends Phaser.Scene {
  constructor() { super({ key: "BootScene" }); }

  preload() {
    window.__OGF_BOOT_ERRORS__ = [];
    this.enemyEntry = null;
    this.load.on("loaderror", file => {
      window.__OGF_BOOT_ERRORS__.push({key:String(file?.key || ""),source:String(file?.src || ""),reason:"load_failed"});
    });
    const assets = assetManifest.assets || {};
    for (const [slot, asset] of Object.entries(assets)) {
      if (slot === "enemyBasic") {
        try {
          validateEnemyEntry(asset);
          const key = asset.key;
          if (Object.entries(assets).some(([s,e]) => s !== slot && (e?.key || `asset-${s}`) === key)) throw new Error("enemyBasic:duplicate_key");
          this.enemyEntry = asset;
          // Bytes are checked BEFORE texture registration. No unverified fallback on failure.
          this.load.binary("ogf-enemy-verified-bytes", asset.path);
        } catch (error) { window.__OGF_BOOT_ERRORS__.push({key:"enemyBasic",reason:error.message}); }
        continue;
      }
      if (!asset || !asset.path) continue;
      const key = asset.key || `asset-${slot}`;
      if (asset.type === "spritesheet") {
        if (!Number.isInteger(asset.frameWidth) || !Number.isInteger(asset.frameHeight)) {
          window.__OGF_BOOT_ERRORS__.push({key,source:asset.path,reason:"spritesheet_missing_frame_dimensions"});
          continue;
        }
        this.load.spritesheet(key, asset.path, {frameWidth:asset.frameWidth,frameHeight:asset.frameHeight});
      } else if (asset.type === "image") { this.load.image(key, asset.path); }
      else { window.__OGF_BOOT_ERRORS__.push({key,source:asset.path,reason:"unsupported_asset_type"}); }
    }
  }

  async create() {
    try {
      if (window.__OGF_BOOT_ERRORS__.length) return;
      const e = this.enemyEntry;
      if (e) {
        const bytes = this.cache.binary.get("ogf-enemy-verified-bytes");
        if (!(bytes instanceof ArrayBuffer) || bytes.byteLength > 16777216) throw new Error("enemyBasic:invalid_bytes");
        if (e.sha256) {
          const h = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), n => n.toString(16).padStart(2,"0")).join("");
          if (h !== e.sha256) throw new Error("enemyBasic:sha256_mismatch");
        }
        const view = new DataView(bytes);
        if (e.type === "spritesheet" && (bytes.byteLength < 24 || view.getUint32(0) !== 0x89504e47 || view.getUint32(4) !== 0x0d0a1a0a || view.getUint32(12) !== 0x49484452)) throw new Error("enemyBasic:png_required");
        const png = bytes.byteLength >= 24 && view.getUint32(0) === 0x89504e47;
        const w = png ? view.getUint32(16) : null, h = png ? view.getUint32(20) : null;
        if (png) validateEnemyPixels(e,w,h);
        const url = URL.createObjectURL(new Blob([bytes]));
        try {
          const image = new Image();
          await new Promise((resolve,reject) => { image.onload=resolve;image.onerror=()=>reject(new Error("enemyBasic:decode_failed"));image.src=url; });
          validateEnemyPixels(e,image.naturalWidth,image.naturalHeight);
          if (png && (image.naturalWidth !== w || image.naturalHeight !== h)) throw new Error("enemyBasic:decoded_dimensions");
          if (e.type === "spritesheet") this.textures.addSpriteSheet(e.key,image,{frameWidth:e.frameWidth,frameHeight:e.frameHeight,endFrame:e.frameCount-1});
          else this.textures.addImage(e.key,image);
        } finally { URL.revokeObjectURL(url);this.cache.binary.remove("ogf-enemy-verified-bytes"); }
      }
      this.scene.start("GameScene");
    } catch (error) {
      this.cache.binary.remove("ogf-enemy-verified-bytes");
      window.__OGF_BOOT_ERRORS__.push({key:"enemyBasic",reason:error.message});
    }
  }
}
