import slots from '../../../../../../../resources/webui/slots.json';
import type { WebUISlotRule } from './types.ts';

export const webUISlots = slots.map(({ agentServer: _agentServer, ...slot }) => slot) as readonly WebUISlotRule[];
