import { systemPath } from '@/linkIntent';

/** expo-router's hook for every link the system hands the app: see src/linkIntent.ts. */
export function redirectSystemPath(event: { path: string; initial: boolean }): string | null {
  return systemPath(event);
}
