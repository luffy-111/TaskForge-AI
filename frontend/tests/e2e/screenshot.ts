import { existsSync, mkdirSync, realpathSync } from 'node:fs'
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'

/**
 * Screenshot output is explicit and run-scoped.
 *
 * - Historical acceptance directories under docs/screenshots/04-c-* are read-only.
 * - Ordinary local/E2E runs default to frontend/test-results/screenshots/<run-id>.
 * - A formal acceptance run may opt in to docs/screenshots/04-d/04-d-1.
 */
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
const REPO_ROOT = resolve(FRONTEND_ROOT, '..')

export function e2eRunId(): string {
  const configured = process.env.E2E_RUN_ID?.trim()
  return configured && /^[A-Za-z0-9._-]{1,80}$/.test(configured) ? configured : `run-${process.pid}`
}

function relativeToRepo(path: string): string {
  return relative(REPO_ROOT, path).split(sep).join('/')
}

/** Resolve symlinks/junctions on the nearest existing ancestor of `path`. */
function realpathExistingAncestor(path: string): string | null {
  let current = resolve(path)
  while (!existsSync(current)) {
    const parent = dirname(current)
    if (parent === current) {
      return null
    }
    current = parent
  }
  try {
    return realpathSync(current)
  } catch {
    return null
  }
}

function assertNotHistorical(rel: string): void {
  if (rel.startsWith('docs/screenshots/04-c-')) {
    throw new Error(`禁止写入历史验收截图目录：${rel}`)
  }
}

export function assertSafeScreenshotDir(input: string): string {
  const absolute = isAbsolute(input) ? resolve(input) : resolve(FRONTEND_ROOT, input)
  const rel = relativeToRepo(absolute)
  if (!rel || rel.startsWith('../') || rel === '..') {
    throw new Error(`截图目录必须位于仓库内：${input}`)
  }
  assertNotHistorical(rel)
  // Lexical checks alone can be bypassed by a symlink/junction placed inside an
  // allowed directory. Verify where the nearest existing ancestor really points.
  const realRoot = realpathExistingAncestor(REPO_ROOT)
  const realTarget = realpathExistingAncestor(absolute)
  if (realRoot && realTarget) {
    const realRel = relative(realRoot, realTarget).split(sep).join('/')
    // Different Windows drives yield an absolute path from relative(); an empty
    // value only means the nearest existing ancestor is the repo root itself.
    if (isAbsolute(realRel) || realRel === '..' || realRel.startsWith('../')) {
      throw new Error(`截图目录实际指向仓库外：${input}`)
    }
    assertNotHistorical(realRel)
  }
  if (
    rel.startsWith('docs/screenshots/04-d/') ||
    rel.startsWith('test-results/') ||
    rel.startsWith('frontend/test-results/')
  ) {
    return absolute
  }
  throw new Error(`截图目录不在允许范围：${rel}`)
}

export function screenshotDir(): string {
  const configured = process.env.E2E_SCREENSHOT_DIR?.trim()
  const directory = configured
    ? assertSafeScreenshotDir(configured)
    : assertSafeScreenshotDir(resolve(FRONTEND_ROOT, 'test-results', 'screenshots', e2eRunId()))
  mkdirSync(directory, { recursive: true })
  return directory
}

export function screenshotPath(name: string): string {
  if (!/^[A-Za-z0-9._-]+\.png$/.test(name)) {
    throw new Error(`非法截图文件名：${name}`)
  }
  return resolve(screenshotDir(), name)
}

export function e2eDbUrlFile(): string {
  return resolve(FRONTEND_ROOT, 'test-results', `e2e-db-url-${e2eRunId()}.txt`)
}
