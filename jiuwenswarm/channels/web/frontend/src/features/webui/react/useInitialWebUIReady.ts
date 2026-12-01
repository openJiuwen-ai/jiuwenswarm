import { useEffect, useState } from 'react';

/** Delay the first ready without dropping mounted views on a later disconnect. */
export function useInitialWebUIReady(ready: boolean): boolean {
  const [initialReady, setInitialReady] = useState(ready);
  useEffect(() => {
    if (ready) setInitialReady(true);
  }, [ready]);
  return initialReady;
}
