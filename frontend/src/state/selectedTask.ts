import { useCallback, useSyncExternalStore } from 'react';

const STORAGE_KEY = 'meridian.selectedTaskId';
const listeners = new Set<() => void>();

export function getSelectedTaskId(): string {
  try {
    return window.localStorage.getItem(STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

export function setSelectedTaskId(taskId: string): void {
  try {
    if (taskId) {
      window.localStorage.setItem(STORAGE_KEY, taskId);
    } else {
      window.localStorage.removeItem(STORAGE_KEY);
    }
  } catch {
    // storage unavailable: still notify in-memory subscribers
  }
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener('storage', listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener('storage', listener);
  };
}

export function useSelectedTaskId(): [string, (taskId: string) => void] {
  const taskId = useSyncExternalStore(subscribe, getSelectedTaskId, () => '');
  const update = useCallback((next: string) => setSelectedTaskId(next), []);
  return [taskId, update];
}
