// A guide or preview must never hide a real alert: close it as soon as the live link reports
// an alert or a stop. Reads the link only; never sends anything.

import { useEffect } from 'react';

import { useLinkSnapshot } from '../link/LinkContext';
import { isUrgent } from '../state/view';

export function useCloseOnRealAlert(open: boolean, close: () => void): void {
  const urgent = isUrgent(useLinkSnapshot());
  useEffect(() => {
    if (open && urgent) close();
  }, [open, urgent, close]);
}
