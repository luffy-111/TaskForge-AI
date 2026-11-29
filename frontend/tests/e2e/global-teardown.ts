import { cleanupE2eDatabases } from './cleanup'

export default function globalTeardown(): void {
  cleanupE2eDatabases()
}
