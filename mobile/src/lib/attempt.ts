import { useRef } from 'react';

import { newClientId } from '../ingestion/dedup';

/**
 * Ids for things a person does once, such as saving an expense or entering a code.
 * Doing the same thing again after an error repeats the id: the first try may have
 * worked, with only its answer lost. `value` is what was entered.
 */
export function useAttempt() {
  const last = useRef({ value: '', id: '' });
  return useRef({
    idFor(value: string): string {
      if (last.current.value !== value) last.current = { value, id: newClientId() };
      return last.current.id;
    },
    /** It worked, so the next time is a new attempt, even with the same value. */
    done() {
      last.current = { value: '', id: '' };
    },
  }).current;
}
