import { cleanupE2eDatabases } from './cleanup'

export default function globalTeardown(): void {
  cleanupE2eDatabases(process.env.E2E_RUN_ID)
}
