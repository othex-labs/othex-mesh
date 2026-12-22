import { test, expect } from '@playwright/test';
import { fork } from 'child_process';
import fs from 'fs';
import os from 'os';
import path from 'path';
import {
  DATABASE_PREFIX,
  checkServerDatabase,
  databaseIsOurs,
  runDatabase,
  serverFiles,
} from '../helpers/database';

/** Start a second runner that only loads its configuration, and return what it says. */
async function listTests(config: string, env: NodeJS.ProcessEnv): Promise<string> {
  const args = ['test', '--list', '--config', config];
  const runner = fork(require.resolve('@playwright/test/cli'), args, { env, silent: true });
  let said = '';
  runner.stdout?.on('data', (text) => (said += text));
  await new Promise((done) => runner.once('close', done));
  return said;
}

// The helpers write to the database directly: never to one that this run did not make.
test.describe('The database of a test run', () => {
  const { E2E_DATABASE_PATH: file, E2E_DATABASE_RUN: run } = process.env;
  const { send } = process;
  const script = process.argv[1];

  test.afterEach(() => {
    process.env.E2E_DATABASE_PATH = file;
    process.env.E2E_DATABASE_RUN = run;
    process.send = send;
    process.argv[1] = script;
  });

  test('is the one the runner made', () => {
    expect(run).toBe(String(process.ppid));
    expect(runDatabase()).toBe(file);
  });

  test('is none left over in the environment', () => {
    const refused = () => {
      expect(databaseIsOurs()).toBe(false);
      expect(() => runDatabase()).toThrow('No test database');
    };
    process.env.E2E_DATABASE_RUN = String(process.pid);
    refused(); // the number of this very process
    process.env.E2E_DATABASE_RUN = run;

    process.send = undefined;
    refused(); // the number of the parent, which did not start this one as a worker
    process.send = send;

    process.argv[1] = path.join('node_modules', '.bin', 'playwright');
    refused(); // a runner, not a worker
    process.argv[1] = script;

    process.env.E2E_DATABASE_PATH = path.join(os.homedir(), 'meshcore.db');
    refused(); // not a test database at all

    process.env.E2E_DATABASE_PATH = file;
    expect(databaseIsOurs()).toBe(true);
  });

  test('is the one the server opened, or no test starts', () => {
    expect(() => checkServerDatabase()).not.toThrow();
    // A folder of this run without the file: the server was started with something else
    const empty = fs.mkdtempSync(DATABASE_PREFIX);
    process.env.E2E_DATABASE_PATH = path.join(empty, 'e2e-test.db');
    expect(() => checkServerDatabase()).toThrow('another database');
    fs.rmSync(empty, { recursive: true });
  });

  test('is the only one the server is told about, however the environment spells it', async () => {
    const own = fs.mkdtempSync(DATABASE_PREFIX);
    const theirs = path.join(own, 'installation.db');
    const config = path.join(own, 'playwright.config.ts');
    const helper = path.resolve(__dirname, '..', 'helpers', 'database');
    fs.writeFileSync(
      config,
      `import { serverFiles, startRun } from ${JSON.stringify(helper)};
       import fs from 'fs';
       import path from 'path';
       startRun();
       const server = { ...process.env, ...serverFiles() };
       const named = Object.keys(server).filter((k) => server[k] === ${JSON.stringify(theirs)});
       console.log('named: ' + JSON.stringify(named));
       const run = path.dirname(server.E2E_DATABASE_PATH);
       const inside = Object.values(serverFiles()).every((f) => path.dirname(f) === run);
       console.log('inside: ' + inside);
       fs.rmSync(run, { recursive: true });
       export default { testDir: '.' };`
    );
    const env = { ...process.env };
    for (const name of ['MESHcore_database_path', 'meshcore_database_path']) env[name] = theirs;
    for (const name of ['MESHCORE_DATABASE_PATH', 'MESHCORE_OTHEX_MESHPIC_STATE']) {
      env[name] = theirs;
    }
    const said = await listTests(config, env);
    fs.rmSync(own, { recursive: true });
    expect(said).toContain('named: []');
    expect(said).toContain('inside: true');
    expect(path.dirname(serverFiles().MESHCORE_OTHEX_MESHPIC_STATE)).toBe(path.dirname(file!));
  });

  test('leaves the server only the radio that is named in capitals', async () => {
    const own = fs.mkdtempSync(DATABASE_PREFIX);
    const config = path.join(own, 'playwright.config.ts');
    const helper = path.resolve(__dirname, '..', 'helpers', 'database');
    fs.writeFileSync(
      config,
      `import { startRun } from ${JSON.stringify(helper)};
       import fs from 'fs';
       import path from 'path';
       startRun();
       const radio = Object.entries(process.env).filter(([k]) => /^meshcore_(tcp|serial|ble)/i.test(k));
       console.log('radio: ' + JSON.stringify(Object.fromEntries(radio)));
       fs.rmSync(path.dirname(process.env.E2E_DATABASE_PATH!), { recursive: true });
       export default { testDir: '.' };`
    );
    const env: NodeJS.ProcessEnv = {};
    for (const [k, v] of Object.entries(process.env)) if (!/^meshcore_/i.test(k)) env[k] = v;
    env.MESHCORE_TCP_HOST = 'test-radio.example';
    for (const name of ['TCP_HOST', 'TCP_PORT', 'SERIAL_PORT', 'BLE_ADDRESS', 'BLE_PIN']) {
      env[`meshcore_${name.toLowerCase()}`] = '';
      env[`MeshCore_${name}`] = 'another';
    }
    const said = await listTests(config, env);
    fs.rmSync(own, { recursive: true });
    expect(said).toContain('radio: {"MESHCORE_TCP_HOST":"test-radio.example"}');
  });

  test('is a new one for a runner that finds one of a run that was cut off', async () => {
    // Everything that run left behind, and a parent with its number that talks over a channel
    const old = fs.mkdtempSync(DATABASE_PREFIX);
    const left = path.join(old, 'e2e-test.db');
    fs.writeFileSync(path.join(old, 'running'), '');
    const config = path.join(old, 'playwright.config.ts');
    const helper = path.resolve(__dirname, '..', 'helpers', 'database');
    fs.writeFileSync(
      config,
      `import { databaseIsOurs } from ${JSON.stringify(helper)};
       console.log('ours: ' + databaseIsOurs());
       export default { testDir: '.' };`
    );
    const said = await listTests(config, {
      ...process.env,
      E2E_DATABASE_PATH: left,
      E2E_DATABASE_RUN: String(process.pid),
    });
    fs.rmSync(old, { recursive: true });
    expect(said).toContain('ours: false');
  });
});
