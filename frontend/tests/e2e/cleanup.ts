import { execFileSync } from 'node:child_process'
import { existsSync, lstatSync, readFileSync, realpathSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { basename, dirname, join, relative, resolve, sep } from 'node:path'

function locateFrontendRoot(): string {
  const cwd = resolve(process.cwd())
  if (existsSync(join(cwd, 'package.json')) && existsSync(join(cwd, 'src'))) {
    return cwd
  }
  const nested = join(cwd, 'frontend')
  if (existsSync(join(nested, 'package.json')) && existsSync(join(nested, 'src'))) {
    return nested
  }
  return cwd
}

const FRONTEND_ROOT = locateFrontendRoot()
const DEFAULT_PG_CTL = resolve(
  FRONTEND_ROOT,
  '../backend/.venv/Lib/site-packages/pgserver/pginstall/bin/pg_ctl.exe',
)

export interface RunResourceManifest {
  run_id: string
  role: 'main' | 'runtime'
  data_dir: string
  db_url_file?: string | null
  backend_pid?: number | null
}

export interface CleanupOptions {
  manifestRoot?: string
  tmpRoot?: string
  pgCtl?: string
  stop?: (dataDir: string) => void
}

export interface CleanupResult {
  removed: string[]
  errors: string[]
}

export function validateRunId(runId: string | undefined): string {
  const value = runId?.trim()
  if (!value || !/^[A-Za-z0-9._-]{1,80}$/.test(value)) {
    throw new Error('E2E_RUN_ID 缺失或格式非法')
  }
  return value
}

function isInside(root: string, candidate: string): boolean {
  const rel = relative(resolve(root), resolve(candidate))
  return rel === '' || (!rel.startsWith('..') && !rel.startsWith(`..${sep}`))
}

export function isOwnedDataDir(
  runId: string,
  dataDir: string,
  tmpRoot: string = tmpdir(),
): boolean {
  validateRunId(runId)
  const absolute = resolve(dataDir)
  if (!existsSync(absolute)) {
    return false
  }
  let info
  try {
    info = lstatSync(absolute)
  } catch {
    return false
  }
  if (!info.isDirectory() || info.isSymbolicLink()) {
    return false
  }
  const prefix = `tf_e2e_pg_${runId}_`
  if (!basename(absolute).startsWith(prefix)) {
    return false
  }
  let realDir: string
  let realTmp: string
  try {
    realDir = realpathSync(absolute)
    realTmp = realpathSync(tmpRoot)
  } catch {
    return false
  }
  return dirname(realDir) === realTmp || isInside(realTmp, realDir)
}

export function manifestPath(
  runId: string,
  role: 'main' | 'runtime',
  manifestRoot: string = resolve(FRONTEND_ROOT, 'test-results'),
): string {
  return resolve(manifestRoot, `e2e-run-${validateRunId(runId)}-${role}.json`)
}

function readManifest(path: string, runId: string, role: 'main' | 'runtime'): RunResourceManifest {
  const parsed: unknown = JSON.parse(readFileSync(path, 'utf8'))
  if (parsed === null || typeof parsed !== 'object') {
    throw new Error(`运行清单格式非法：${path}`)
  }
  const manifest = parsed as Partial<RunResourceManifest>
  if (
    manifest.run_id !== runId ||
    manifest.role !== role ||
    typeof manifest.data_dir !== 'string'
  ) {
    throw new Error(`运行清单归属不符：${path}`)
  }
  return manifest as RunResourceManifest
}

/**
 * Windows may still hold a handle for a few milliseconds after pg_ctl reports
 * success. Retry only this exact owned directory; never scan or widen scope.
 */
function removeOwnedDir(dataDir: string): void {
  let lastError: unknown = null
  for (let attempt = 0; attempt < 10; attempt += 1) {
    try {
      rmSync(dataDir, { recursive: true, force: true })
      return
    } catch (cause) {
      lastError = cause
      const code = (cause as NodeJS.ErrnoException).code
      if (code !== 'EPERM' && code !== 'EBUSY' && code !== 'ENOTEMPTY') {
        throw cause
      }
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 200)
    }
  }
  throw lastError
}

/**
 * Clean exactly the resources recorded for this run. There is deliberately no
 * directory scan and no prefix-based bulk deletion: a missing or mismatched
 * manifest is a no-op/error, never a reason to widen the cleanup scope.
 */
export function cleanupRunResources(runId: string, options: CleanupOptions = {}): CleanupResult {
  const validRunId = validateRunId(runId)
  const manifestRoot = options.manifestRoot ?? resolve(FRONTEND_ROOT, 'test-results')
  const tmpRoot = options.tmpRoot ?? tmpdir()
  const pgCtl = options.pgCtl ?? DEFAULT_PG_CTL
  const stop =
    options.stop ??
    ((dataDir: string): void => {
      execFileSync(pgCtl, ['-D', dataDir, '-m', 'fast', 'stop'], {
        stdio: 'ignore',
        timeout: 15_000,
      })
    })
  const result: CleanupResult = { removed: [], errors: [] }

  for (const role of ['main', 'runtime'] as const) {
    const path = manifestPath(validRunId, role, manifestRoot)
    if (!existsSync(path)) {
      continue
    }
    let manifest: RunResourceManifest
    try {
      manifest = readManifest(path, validRunId, role)
      if (!isOwnedDataDir(validRunId, manifest.data_dir, tmpRoot)) {
        throw new Error(`临时数据库目录不属于当前运行：${manifest.data_dir}`)
      }
      if (!existsSync(pgCtl) && options.stop === undefined) {
        throw new Error(`pg_ctl 不存在，无法安全停止：${pgCtl}`)
      }
      stop(manifest.data_dir)
      removeOwnedDir(manifest.data_dir)
      if (manifest.db_url_file && isInside(manifestRoot, manifest.db_url_file)) {
        rmSync(manifest.db_url_file, { force: true })
      }
      rmSync(path, { force: true })
      result.removed.push(manifest.data_dir)
    } catch (cause) {
      result.errors.push(`${role}: ${cause instanceof Error ? cause.message : String(cause)}`)
    }
  }
  return result
}

/**
 * Playwright globalTeardown entry point. Without a run id we cannot prove
 * ownership, so do nothing rather than scanning the temp directory.
 */
export function cleanupE2eDatabases(runId: string | undefined = process.env.E2E_RUN_ID): void {
  if (!runId) {
    console.warn('E2E cleanup skipped: E2E_RUN_ID is not set')
    return
  }
  const result = cleanupRunResources(runId)
  for (const error of result.errors) {
    console.error(`E2E cleanup error: ${error}`)
  }
}
