import { mkdirSync, mkdtempSync, rmdirSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { assertSafeScreenshotDir, e2eRunId, screenshotDir, screenshotPath } from '../e2e/screenshot'
import { cleanupRunResources, isOwnedDataDir, manifestPath, validateRunId } from '../e2e/cleanup'

afterEach(() => {
  vi.unstubAllEnvs()
})

describe('screenshot output isolation', () => {
  it('rejects historical acceptance directories', () => {
    expect(() => assertSafeScreenshotDir('../docs/screenshots/04-c-1')).toThrow(/历史验收/)
    expect(() => assertSafeScreenshotDir('../docs/screenshots/04-c-2')).toThrow(/历史验收/)
    expect(() => assertSafeScreenshotDir('../docs/screenshots/04-c-3')).toThrow(/历史验收/)
    expect(() => assertSafeScreenshotDir('../docs/screenshots/04-c-1/../04-c-2')).toThrow(
      /历史验收/,
    )
  })

  it('accepts only the 04-D acceptance directory or test-results', () => {
    expect(assertSafeScreenshotDir('../docs/screenshots/04-d/04-d-1')).toMatch(
      /docs[\\/]screenshots[\\/]04-d[\\/]04-d-1$/,
    )
    expect(assertSafeScreenshotDir('../test-results/screenshots/run-1')).toMatch(
      /test-results[\\/]screenshots[\\/]run-1$/,
    )
    expect(() => assertSafeScreenshotDir('../docs/screenshots/other')).toThrow(/允许范围/)
  })

  it('defaults to a per-run test-results directory and never writes history', () => {
    vi.stubEnv('E2E_RUN_ID', 'run-a')
    const first = screenshotDir()
    vi.stubEnv('E2E_RUN_ID', 'run-b')
    const second = screenshotDir()
    expect(first).toMatch(/test-results[\\/]screenshots[\\/]run-a$/)
    expect(second).toMatch(/test-results[\\/]screenshots[\\/]run-b$/)
    expect(first).not.toBe(second)
    expect(e2eRunId()).toBe('run-b')
    expect(screenshotPath('evidence.png')).toBe(join(second, 'evidence.png'))
    expect(() => screenshotPath('../escape.png')).toThrow(/非法截图文件名/)
  })

  it('refuses an explicit historical directory even via env', () => {
    vi.stubEnv('E2E_SCREENSHOT_DIR', '../docs/screenshots/04-c-2')
    expect(() => screenshotDir()).toThrow(/历史验收/)
  })

  it('refuses a junction that redirects an allowed directory outside the repo', () => {
    const outside = mkdtempSync(join(tmpdir(), 'tf_shot_outside_'))
    const link = join(process.cwd(), 'test-results', `screenshot-link-${process.pid}-${Date.now()}`)
    mkdirSync(join(process.cwd(), 'test-results'), { recursive: true })
    try {
      symlinkSync(outside, link, 'junction')
      expect(() => assertSafeScreenshotDir(link)).toThrow(/仓库外/)
      expect(() => assertSafeScreenshotDir(join(link, 'child'))).toThrow(/仓库外/)
    } catch (cause) {
      // Windows without junction privileges: the lexical checks are covered above.
      if ((cause as NodeJS.ErrnoException).code !== 'EPERM') {
        throw cause
      }
    } finally {
      try {
        rmdirSync(link)
      } catch {
        // The link may not have been created.
      }
      rmSync(outside, { recursive: true, force: true })
    }
  })
})

function writeManifest(
  manifestRoot: string,
  runId: string,
  role: 'main' | 'runtime',
  dataDir: string,
): void {
  mkdirSync(manifestRoot, { recursive: true })
  writeFileSync(
    manifestPath(runId, role, manifestRoot),
    JSON.stringify({
      run_id: runId,
      role,
      data_dir: dataDir,
      db_url_file: null,
      backend_pid: null,
    }),
  )
}

describe('E2E temporary resource ownership', () => {
  it('validates run ids and refuses traversal', () => {
    expect(validateRunId('run-1')).toBe('run-1')
    expect(() => validateRunId('../run')).toThrow()
    expect(() => validateRunId('')).toThrow()
  })

  it('cleans only the current run and leaves another run untouched', () => {
    const root = mkdtempSync(join(tmpdir(), 'tf_e2e_owner_'))
    const manifestRoot = join(root, 'manifests')
    const a = join(root, 'tf_e2e_pg_run-a_alpha')
    const b = join(root, 'tf_e2e_pg_run-b_beta')
    mkdirSync(a)
    mkdirSync(b)
    writeManifest(manifestRoot, 'run-a', 'main', a)
    writeManifest(manifestRoot, 'run-b', 'main', b)

    const result = cleanupRunResources('run-a', {
      manifestRoot,
      tmpRoot: root,
      pgCtl: 'unused',
      stop: () => undefined,
    })

    expect(result.errors).toEqual([])
    expect(result.removed).toEqual([a])
    expect(isOwnedDataDir('run-b', b, root)).toBe(true)
    expect(isOwnedDataDir('run-a', a, root)).toBe(false)
  })

  it('refuses a manifest whose directory belongs to another run', () => {
    const root = mkdtempSync(join(tmpdir(), 'tf_e2e_owner_'))
    const manifestRoot = join(root, 'manifests')
    const foreign = join(root, 'tf_e2e_pg_run-b_beta')
    mkdirSync(foreign)
    writeManifest(manifestRoot, 'run-a', 'main', foreign)

    const result = cleanupRunResources('run-a', {
      manifestRoot,
      tmpRoot: root,
      pgCtl: 'unused',
      stop: () => undefined,
    })

    expect(result.errors).toHaveLength(1)
    expect(result.removed).toEqual([])
    expect(isOwnedDataDir('run-b', foreign, root)).toBe(true)
  })

  it('refuses symlinked or missing directories', () => {
    const root = mkdtempSync(join(tmpdir(), 'tf_e2e_owner_'))
    const target = join(root, 'tf_e2e_pg_run-a_target')
    mkdirSync(target)
    const link = join(root, 'tf_e2e_pg_run-a_link')
    try {
      symlinkSync(target, link, 'junction')
      expect(isOwnedDataDir('run-a', link, root)).toBe(false)
    } catch {
      // Windows without symlink privileges: the traversal check is covered above.
    }
    expect(isOwnedDataDir('run-a', join(root, 'tf_e2e_pg_run-a_missing'), root)).toBe(false)
  })

  it('is idempotent and ignores a missing manifest', () => {
    const root = mkdtempSync(join(tmpdir(), 'tf_e2e_owner_'))
    const manifestRoot = join(root, 'manifests')
    const missing = cleanupRunResources('run-a', {
      manifestRoot,
      tmpRoot: root,
      pgCtl: 'unused',
      stop: () => undefined,
    })
    expect(missing).toEqual({ removed: [], errors: [] })

    const data = join(root, 'tf_e2e_pg_run-a_alpha')
    mkdirSync(data)
    writeManifest(manifestRoot, 'run-a', 'main', data)
    expect(
      cleanupRunResources('run-a', {
        manifestRoot,
        tmpRoot: root,
        pgCtl: 'unused',
        stop: () => undefined,
      }).removed,
    ).toEqual([data])
    expect(
      cleanupRunResources('run-a', {
        manifestRoot,
        tmpRoot: root,
        pgCtl: 'unused',
        stop: () => undefined,
      }),
    ).toEqual({ removed: [], errors: [] })
  })
})
