import fs from 'fs';
import os from 'os';
import path from 'path';

/** Every run has its database in a new folder that starts like this (playwright.config.ts). */
export const DATABASE_PREFIX = path.join(os.tmpdir(), 'othex-mesh-e2e-');

// In the runner's own memory: nothing left over in an environment can look like it
const memory = globalThis as { othexTestDatabase?: string };

/** Playwright runs its workers from a script inside its own library, the runner from its
 * command. Only a runner that has loaded the configuration starts workers, so what a worker
 * finds in its environment is from its own run. */
const isWorker = () =>
  process.send !== undefined && /[\\/]playwright[\\/]lib[\\/]/.test(process.argv[1] ?? '');

/** What the server under test keeps in files. */
const FILE_SETTINGS = ['MESHCORE_DATABASE_PATH', 'MESHCORE_OTHEX_MESHPIC_STATE'];

/** This process is the runner: make the database folder of its run. The server inherits the
 * runner's environment and reads its settings in any case, so a second spelling could name
 * another radio than the one checked for. Only the documented one, in capitals, stays. */
export function startRun(): void {
  for (const name of Object.keys(process.env)) {
    const documented = name.toUpperCase();
    const twice = documented.startsWith('MESHCORE_') && name !== documented;
    if (twice || FILE_SETTINGS.includes(documented)) delete process.env[name];
  }
  const file = path.join(fs.mkdtempSync(DATABASE_PREFIX), 'e2e-test.db');
  memory.othexTestDatabase = file;
  process.env.E2E_DATABASE_PATH = file;
  process.env.E2E_DATABASE_RUN = String(process.pid);
}

/** Was the database in the environment made by this run? True in the runner once it has made
 * one, and in its workers. A runner never takes one over: whatever its environment says is
 * left from another run, also when that one was cut off. */
export function databaseIsOurs(): boolean {
  const file = process.env.E2E_DATABASE_PATH;
  if (!file || !path.resolve(file).startsWith(DATABASE_PREFIX)) return false;
  if (memory.othexTestDatabase !== undefined) return memory.othexTestDatabase === file;
  return isWorker() && process.env.E2E_DATABASE_RUN === String(process.ppid);
}

/** The files of the server under test, for its environment: all in the folder of this run. */
export function serverFiles(): Record<string, string> {
  const file = runDatabase();
  return {
    MESHCORE_DATABASE_PATH: file,
    MESHCORE_OTHEX_MESHPIC_STATE: path.join(path.dirname(file), 'meshpic-session.json'),
  };
}

/** The folder was new, so the file is there only when the server opened this database. */
export function checkServerDatabase(): void {
  if (!fs.existsSync(runDatabase())) {
    throw new Error('The server uses another database than this run: nothing was tested.');
  }
}

/** The database of this run, for the helpers that write to it directly. */
export function runDatabase(): string {
  const file = process.env.E2E_DATABASE_PATH;
  if (!file || !databaseIsOurs()) {
    throw new Error('No test database: start these tests with playwright.config.ts');
  }
  return file;
}
