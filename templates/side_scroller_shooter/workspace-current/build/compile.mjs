// Fixed Phase 3 adapter: trusted template/config + versioned source, no game execution.
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { createRequire } from 'node:module';
const [factory, template] = process.argv.slice(2);
const require = createRequire(factory + '/tooling/game-build/package.json');
const esbuild = require('esbuild');
const phaser = path.dirname(require.resolve('phaser/package.json'));
const hash = x => crypto.createHash('sha256').update(x).digest('hex');
if (esbuild.version !== '0.25.12' || JSON.parse(await fs.readFile(phaser+'/package.json')).version !== '3.90.0') throw new Error('Toolchain drift');
const contract = JSON.parse(await fs.readFile('harness-source.json'));
const sources = new Map();
const expected = ['src/entities/PlayerController.js','src/main.js','src/scenes/BootScene.js','src/scenes/GameScene.js'];
if (JSON.stringify(Object.keys(contract.files).sort()) !== JSON.stringify(expected)) throw new Error('Source inventory');
for (const name of expected) {
  const bytes = await fs.readFile(name);
  if (hash(bytes) !== contract.files[name].sha256) throw new Error('Source SHA mismatch');
  sources.set(name, bytes);
}
for (const name of ['src/main.js','src/scenes/BootScene.js']) {
  if (hash(sources.get(name)) !== hash(await fs.readFile(template+'/'+name))) throw new Error('Trusted bootstrap changed');
}
const configHashes = {};
for (const name of ['config/game-config.json','config/asset-manifest.json']) {
  const bytes = await fs.readFile(template+'/'+name);
  JSON.parse(bytes); sources.set(name, bytes); configHashes[name] = hash(bytes);
}
const plugin = {name:'phase3-frozen-sources',setup(build) {
  build.onResolve({filter:/.*/}, args => {
    if (args.kind === 'entry-point') return {path:'src/main.js',namespace:'source'};
    if (args.kind === 'dynamic-import' || args.kind === 'require-call') throw new Error('Dynamic imports/require denied');
    if (args.path === 'phaser') return {path:'phaser',namespace:'engine'};
    if (!args.path.startsWith('.')) throw new Error('External imports denied');
    const name = path.posix.normalize(path.posix.join(path.posix.dirname(args.importer),args.path));
    if (!sources.has(name)) throw new Error('Unregistered import '+name);
    return {path:name,namespace:'source'};
  });
  build.onLoad({filter:/.*/,namespace:'engine'},()=>({contents:'export default globalThis.Phaser;',loader:'js'}));
  build.onLoad({filter:/.*/,namespace:'source'},args=>({contents:sources.get(args.path),loader:args.path.endsWith('.json')?'json':'js'}));
}};
const bundle = await esbuild.build({entryPoints:['src/main.js'],bundle:true,write:false,outfile:'game.js',
  platform:'browser',format:'iife',target:'es2022',charset:'utf8',tsconfigRaw:{},plugins:[plugin],logLevel:'silent'});
if (bundle.warnings.length) throw new Error('Build warnings');
const html = (await fs.readFile(template+'/public/index.html','utf8')).replace('<script src="./game.js"></script>',
  '<script src="vendor/phaser.min.js"></script><script src="game.js"></script>');
if (!html.includes('vendor/phaser.min.js')) throw new Error('Unexpected trusted HTML script layout');
const outputs = {'index.html':Buffer.from(html),'game.js':bundle.outputFiles[0].contents,
  'vendor/phaser.min.js':await fs.readFile(phaser+'/dist/phaser.min.js'),
  'vendor/PHASER-LICENSE.txt':await fs.readFile(phaser+'/LICENSE.md')};
await fs.mkdir('dist');
const files = {};
for (const [name, bytes] of Object.entries(outputs)) {
  await fs.mkdir(path.dirname('dist/'+name),{recursive:true});
  await fs.writeFile('dist/'+name,bytes,{flag:'wx'}); files[name]={sha256:hash(bytes),bytes:bytes.length};
}
const manifest = {kind:'phase3-template-build-1',source_sha256:contract.tree_sha256,
  config_sha256:configHashes,template_sha256:hash(await fs.readFile(template+'/template-manifest.json')),
  lock_sha256:hash(await fs.readFile(factory+'/tooling/game-build/package-lock.json')),
  tools:{phaser:'3.90.0',esbuild:esbuild.version},files};
await fs.writeFile('dist/build-manifest.json',JSON.stringify(manifest),{flag:'wx'});
console.log(JSON.stringify(manifest));
