import { defineConfig } from '@playwright/test';
import path from 'path';
import { databaseIsOurs, serverFiles, startRun } from './helpers/database';

const projectRoot = path.resolve(__dirname, '..', '..');

// A new database for every run, in a new folder: never one that holds anything else, also when
// the environment names one. The workers load this file too and inherit the run's path.
if (!databaseIsOurs()) startRun();

export default defineConfig({
  testDir: './specs',
  globalSetup: './global-setup.ts',

  // Radio operations are slow — generous timeouts
  timeout: 60_000,
  expect: { timeout: 15_000 },

  // Give hardware-backed flows one automatic retry before marking the test failed.
  retries: 1,

  // Run tests serially — single radio means no parallelism
  fullyParallel: false,
  workers: 1,

  reporter: [['list'], ['html', { open: 'never' }]],

  use: {
    baseURL: 'http://localhost:8001',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    // Dismiss the security warning modal that blocks interaction on fresh browser contexts
    storageState: {
      cookies: [],
      origins: [
        {
          origin: 'http://localhost:8001',
          localStorage: [{ name: 'meshcore_security_warning_acknowledged', value: 'true' }],
        },
      ],
    },
  },

  projects: [
    {
      name: 'chromium',
      use: { browserName: 'chromium' },
    },
  ],

  webServer: {
    command: `bash -c '
      set -e
      if [ -z "$MESHCORE_SERIAL_PORT$MESHCORE_TCP_HOST$MESHCORE_BLE_ADDRESS" ]; then
        echo "Name the test radio, in capitals: MESHCORE_SERIAL_PORT, MESHCORE_TCP_HOST or MESHCORE_BLE_ADDRESS." >&2
        echo "Its contacts and channels move into the test database. See CONTRIBUTING.md." >&2
        exit 1
      fi
      echo "[e2e] $(date +%T.%3N) Building the frontend..."
      (
        cd frontend
        [ node_modules/.package-lock.json -nt package-lock.json ] || npm ci
        npm run build
      )
      echo "[e2e] $(date +%T.%3N) Launching uvicorn..."
      exec uv run --no-env-file uvicorn app.main:app --host 127.0.0.1 --port 8001
    '`,
    cwd: projectRoot,
    port: 8001,
    reuseExistingServer: false,
    timeout: 300_000,
    env: {
      ...serverFiles(),
      // Everything else, the radio included, comes from the environment of the run (startRun)
    },
  },
});
