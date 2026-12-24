export function instructionErrorKey(code?: string) {
  switch (code) {
    case 'instruction_approval_required':
      return 'appMarket.instructionApprovalRequired';
    case 'instruction_interrupted':
      return 'appMarket.instructionInterrupted';
    case 'instruction_workspace_failed':
      return 'appMarket.instructionWorkspaceFailed';
    case 'instruction_timeout':
      return 'appMarket.instructionTimeout';
    default:
      return undefined;
  }
}
