import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const readJson = (relativePath) =>
  JSON.parse(fs.readFileSync(path.join(root, relativePath), "utf8"));

const manifest = readJson("template-manifest.json");
const config = readJson("config/game-config.json");
const assets = readJson("config/asset-manifest.json");

const errors = [];
const check = (condition, message) => {
  if (!condition) errors.push(message);
};

check(manifest.templateId === "side_scroller_shooter", "Unexpected templateId");
check(manifest.gameTypeId === "side_scroller_action", "Unexpected gameTypeId");
check(manifest.engine?.name === "Phaser" && manifest.engine?.version === "3.90.0", "Phaser contract mismatch");
check(config.templateId === manifest.templateId, "game-config templateId mismatch");
check(config.gameTypeId === manifest.gameTypeId, "game-config gameTypeId mismatch");
check(config.viewport?.width === 960 && config.viewport?.height === 540, "Viewport must remain 960x540");
check(config.world?.width >= config.viewport.width, "World width must be at least viewport width");
check(config.world?.exitX > config.player?.spawnX && config.world?.exitX < config.world?.width, "exitX must be inside the world");
check(Array.isArray(config.enemies) && config.enemies.length > 0, "At least one enemy is required");
check(Array.isArray(config.level?.platforms), "level.platforms must be an array");

const ids = new Set();
for (const enemy of config.enemies || []) {
  check(enemy.archetype === "walker", `Unsupported enemy archetype: ${enemy.archetype}`);
  check(!ids.has(enemy.id), `Duplicate enemy id: ${enemy.id}`);
  ids.add(enemy.id);
  check(enemy.x >= 0 && enemy.x < config.world.width, `Enemy ${enemy.id} is outside world bounds`);
}

const allowedSlots = new Set(["playerRun", "enemyBasic", "background", "ground", "projectile"]);
for (const [slot, asset] of Object.entries(assets.assets || {})) {
  check(allowedSlots.has(slot), `Unknown asset slot: ${slot}`);
  check(["image", "spritesheet"].includes(asset.type), `Invalid type for ${slot}`);
  check(typeof asset.key === "string" && asset.key.length > 0, `Missing key for ${slot}`);
  check(
    typeof asset.path === "string" &&
    asset.path.startsWith("/assets/generated/") &&
    !asset.path.includes("..") &&
    !asset.path.includes("\\"),
    `Unsafe asset path for ${slot}`
  );

  const localPath = path.join(root, "public", asset.path.replace(/^\//, ""));
  check(fs.existsSync(localPath), `Manifest asset file missing for ${slot}: ${asset.path}`);

  if (asset.type === "spritesheet") {
    check(Number.isInteger(asset.frameWidth) && asset.frameWidth > 0, `Invalid frameWidth for ${slot}`);
    check(Number.isInteger(asset.frameHeight) && asset.frameHeight > 0, `Invalid frameHeight for ${slot}`);
  }
}

if (errors.length) {
  console.error("Template validation failed:");
  for (const error of errors) console.error(`- ${error}`);
  process.exit(1);
}

console.log("Template validation passed.");
console.log(`Template: ${manifest.templateId}@${manifest.templateVersion}`);
console.log(`Configured enemies: ${config.enemies.length}`);
console.log(`Bound art assets: ${Object.keys(assets.assets || {}).length}`);
