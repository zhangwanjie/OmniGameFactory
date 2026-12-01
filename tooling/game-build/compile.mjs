// Host-owned compiler: parses/bundles model source; never imports or runs it.
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import * as esbuild from 'esbuild';

const require = createRequire(import.meta.url);
const toolRoot = path.dirname(fileURLToPath(import.meta.url));
const templateRoot = path.resolve(toolRoot, '../../templates/phaser');
const cwd = path.resolve(process.cwd());
const hash = data => crypto.createHash('sha256').update(data).digest('hex');
const contractName = 'harness-source.json';

async function regular(file, limit = 2 * 1024 * 1024) {
  let current = path.resolve(file);
  while (true) {
    const info = await fs.lstat(current);
    if (info.isSymbolicLink()) throw new Error('Links are not allowed in compile inputs');
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
  const info = await fs.stat(file);
  if (!info.isFile() || info.nlink !== 1 || info.size > limit) throw new Error('Invalid bounded compile input');
  const data = await fs.readFile(file);
  if (data.length > limit) throw new Error('Compile input exceeded its size budget');
  return data;
}

function sourceName(value) {
  if (typeof value !== 'string' || value.length > 240 || !/^(src|assets)\//.test(value)
      || value.includes('\\') || path.posix.normalize(value) !== value
      || value.split('/').some(part => !part || part.startsWith('.') || /[\x00-\x1f:*?"<>|]/.test(part))) {
    throw new Error('Invalid compile source path');
  }
  return value;
}

async function compile() {
  const contract = JSON.parse((await regular(path.join(cwd, contractName), 128 * 1024)).toString('utf8'));
  if (!contract.files || !/^[0-9a-f]{64}$/.test(contract.tree_sha256) || Object.keys(contract.files).length > 128) throw new Error('Invalid source contract');
  const sources = new Map();
  let total = 0;
  for (const [name, entry] of Object.entries(contract.files)) {
    sourceName(name);
    const data = await regular(path.join(cwd, name), 256 * 1024);
    total += data.length;
    if (hash(data) !== entry.sha256 || data.length !== entry.bytes || total > 2 * 1024 * 1024) throw new Error('Compile source does not match its recorded hash');
    sources.set(name, data);
  }
  if (!sources.has('src/main.js')) throw new Error('Trusted entry point is missing');
  const trustedMain = await regular(path.join(templateRoot, 'src/main.js'));
  if (hash(trustedMain) !== hash(sources.get('src/main.js'))) throw new Error('Trusted entry point was modified');
  const toolPackage = JSON.parse(await fs.readFile(path.join(toolRoot, 'package.json'), 'utf8'));
  const phaserRoot = path.dirname(require.resolve('phaser/package.json'));
  const phaserPackage = JSON.parse(await fs.readFile(path.join(phaserRoot, 'package.json'), 'utf8'));
  if (esbuild.version !== '0.25.12' || phaserPackage.version !== '3.90.0'
      || toolPackage.dependencies.esbuild !== esbuild.version || toolPackage.dependencies.phaser !== phaserPackage.version) throw new Error('Unexpected build dependency version');

  const plugin = {
    name: 'host-source-allowlist',
    setup(build) {
      build.onResolve({ filter: /.*/ }, args => {
        if (args.kind === 'entry-point') return { path: 'src/main.js', namespace: 'job-source' };
        if (args.kind === 'dynamic-import' || args.kind === 'require-resolve') throw new Error('Dynamic imports are not supported');
        if (args.path === 'phaser') return { path: 'phaser', namespace: 'host-phaser' };
        if (!args.path.startsWith('.')) throw new Error('Only Phaser and relative source imports are allowed');
        const name = sourceName(path.posix.normalize(path.posix.join(path.posix.dirname(args.importer), args.path)));
        if (!sources.has(name)) throw new Error('Import is not in the source manifest');
        return { path: name, namespace: 'job-source' };
      });
      build.onLoad({ filter: /.*/, namespace: 'host-phaser' }, () => ({ contents: 'const Phaser = globalThis.Phaser; export default Phaser;', loader: 'js' }));
      build.onLoad({ filter: /.*/, namespace: 'job-source' }, args => {
        const data = sources.get(args.path);
        if (!data) throw new Error('Unregistered source read');
        const extension = path.posix.extname(args.path);
        const loader = ({ '.js': 'js', '.ts': 'ts', '.json': 'json', '.css': 'css', '.svg': 'text', '.txt': 'text' })[extension];
        if (!loader) throw new Error('Unsupported source loader');
        return { contents: data, loader };
      });
    },
  };
  const result = await esbuild.build({
    absWorkingDir: cwd, entryPoints: ['src/main.js'], bundle: true, write: false,
    outfile: path.join(cwd, 'dist/game.js'), platform: 'browser', format: 'iife',
    target: 'es2022', charset: 'utf8', sourcemap: false, metafile: true,
    tsconfigRaw: { compilerOptions: {} }, logLevel: 'silent', plugins: [plugin],
  });
  if (result.warnings.length || Object.values(result.metafile.outputs).some(item => item.imports.some(entry => entry.external))) throw new Error('Build contains unresolved imports or warnings');
  const outputs = new Map();
  for (const file of result.outputFiles) {
    const name = path.relative(path.join(cwd, 'dist'), file.path).replaceAll(path.sep, '/');
    if (!['game.js', 'game.css'].includes(name)) throw new Error('Unexpected compiler output');
    outputs.set(name, Buffer.from(file.contents));
  }
  if (!outputs.has('game.css')) outputs.set('game.css', Buffer.from('/* No generated CSS. */\n'));
  const index = await regular(path.join(templateRoot, 'index.html'));
  const styles = await regular(path.join(templateRoot, 'styles.css'));
  const runtime = await regular(path.join(phaserRoot, 'dist/phaser.min.js'), 8 * 1024 * 1024);
  outputs.set('index.html', index);
  outputs.set('styles.css', styles);
  outputs.set('vendor/phaser.min.js', runtime);
  outputs.set('vendor/PHASER-LICENSE.txt', await regular(path.join(phaserRoot, 'LICENSE.md')));
  for (const [name, content] of sources) if (name.startsWith('assets/')) outputs.set(name, content);
  const manifest = { schema_version: '1', kind: 'phaser-browser-bundle', source_sha256: contract.tree_sha256,
    engine: { name: 'phaser', version: phaserPackage.version }, builder: { name: 'esbuild', version: esbuild.version },
    dependency_lock_sha256: hash(await regular(path.join(toolRoot, 'package-lock.json'))),
    trusted_template: { entry_sha256: hash(trustedMain), index_sha256: hash(index), styles_sha256: hash(styles) },
    files: Object.fromEntries([...outputs].sort().map(([name, content]) => [name, { sha256: hash(content), bytes: content.length }])) };
  const dist = path.join(cwd, 'dist');
  await fs.mkdir(dist); // A fresh build may not overwrite an existing output directory.
  for (const [name, content] of outputs) {
    const destination = path.join(dist, name);
    await fs.mkdir(path.dirname(destination), { recursive: true });
    await fs.writeFile(destination, content, { flag: 'wx' });
  }
  await fs.writeFile(path.join(dist, 'build-manifest.json'), JSON.stringify(manifest, null, 2) + '\n', { flag: 'wx' });
  console.log(JSON.stringify({ kind: manifest.kind, source_sha256: manifest.source_sha256, engine: manifest.engine,
    builder: manifest.builder, output_count: outputs.size, browser_tested: false }));
}

try { await compile(); }
catch (error) {
  const messages = error.errors?.map(item => ({ text: item.text, file: item.location?.file, line: item.location?.line })).slice(0, 3);
  console.error(JSON.stringify({ error: messages ?? error.message }));
  process.exitCode = 1;
} finally { esbuild.stop(); }
