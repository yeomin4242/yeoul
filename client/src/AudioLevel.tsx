import React, {memo, useSyncExternalStore} from "react";

type Levels = {micLevel: number; systemLevel: number};
type Source = "mic" | "system";

export function createAudioLevels() {
  let current: Levels = {micLevel: 0, systemLevel: 0};
  const listeners = new Set<() => void>();
  return {
    update(value: Levels) {
      if (!Number.isFinite(value.micLevel) || !Number.isFinite(value.systemLevel)) return;
      if (current.micLevel === value.micLevel && current.systemLevel === value.systemLevel) return;
      current = {micLevel: value.micLevel, systemLevel: value.systemLevel};
      listeners.forEach(listener => listener());
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    get(source: Source) { return source === "mic" ? current.micLevel : current.systemLevel; },
  };
}

export const AudioLevel = memo(function AudioLevel({store, source, active}: {
  store: ReturnType<typeof createAudioLevels>; source: Source; active: boolean;
}) {
  const level = useSyncExternalStore(store.subscribe, () => store.get(source));
  return <i className="level" aria-hidden="true"><i style={{width: `${Math.min(100, (active ? level : 0) * 800)}%`}} /></i>;
});
