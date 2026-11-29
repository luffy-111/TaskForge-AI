import { execFileSync } from 'node:child_process'
import { existsSync, readdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const PREFIX = 'tf_e2e_pg_'

/**
 * Playwright 在 Windows 上会强制结束 webServer 进程树，后端脚本的 finally
 * 可能来不及执行。这里按固定前缀清理仍存活的隔离 PostgreSQL 集群。
 */
export function cleanupE2eDatabases(): void {
  const dbUrlFile = resolve('.e2e-db-url')
  if (existsSync(dbUrlFile)) {
    rmSync(dbUrlFile, { force: true })
  }
  const pgCtl = resolve('../backend/.venv/Lib/site-packages/pgserver/pginstall/bin/pg_ctl.exe')
  const root = tmpdir()
  for (const name of readdirSync(root)) {
    if (!name.startsWith(PREFIX)) {
      continue
    }
    const dataDir = join(root, name)
    if (existsSync(pgCtl)) {
      try {
        execFileSync(pgCtl, ['-D', dataDir, '-m', 'fast', 'stop'], {
          stdio: 'ignore',
          timeout: 15_000,
        })
      } catch {
        // 集群可能已经停止；仍然尝试删除目录。
      }
    }
    try {
      rmSync(dataDir, { recursive: true, force: true })
    } catch {
      // 仍有进程持有文件句柄时，下次启动前的 cleanup 会再次尝试。
    }
  }
}
