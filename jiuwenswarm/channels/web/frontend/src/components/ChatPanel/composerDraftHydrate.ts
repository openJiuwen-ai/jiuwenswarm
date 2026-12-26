/**
 * Rebuild composer chips after session switches.
 *
 * Plain ``inputValue`` stores slash chips as ``/<name>…`` text and omits skill
 * chips entirely (skills live in sessionStore.selectedSkills). Setting
 * ``textContent`` alone therefore drops the blue /persist chip (#5771).
 */

/** Slash commands that become contenteditable=false chips while drafting. */
export const COMPOSER_SLASH_CHIP_COMMANDS: readonly string[] = ['persist'];

export function isComposerSlashChipCommand(name: string): boolean {
  const lower = name.trim().toLowerCase();
  return COMPOSER_SLASH_CHIP_COMMANDS.some((command) => command === lower);
}

/**
 * If ``text`` starts with a chipable slash command, split it into the command
 * name and the remaining plain text (including any leading whitespace/args).
 */
export function splitComposerSlashChip(text: string): { command: string | null; rest: string } {
  const match = /^\/([^\s/]+)([\s\S]*)$/.exec(text);
  if (!match) return { command: null, rest: text };
  const name = match[1].toLowerCase();
  if (!isComposerSlashChipCommand(name)) return { command: null, rest: text };
  return { command: name, rest: match[2] };
}

function composerNodeText(node: Node): string {
  if (node.nodeType === 1) {
    const element = node as HTMLElement;
    if (element.getAttribute('contenteditable') === 'false') {
      if (element.dataset.slashCommand) return `/${element.dataset.slashCommand}`;
      if (element.dataset.composerToken) {
        const prefix = element.dataset.composerToken === 'role' ? '$' : '@';
        return `${prefix}${element.dataset.value || element.textContent || ''}`;
      }
      return '';
    }
    return Array.from(node.childNodes, composerNodeText).join('');
  }
  if (node.nodeType === 11) {
    return Array.from(node.childNodes, composerNodeText).join('');
  }
  return (node.textContent || '').replace(/[\u200B\uFEFF]/g, '');
}

export function readComposerText(editor: HTMLElement): string {
  return Array.from(editor.childNodes, composerNodeText).join('');
}

/**
 * Read plain composer text from the editor start to the range's end boundary.
 *
 * The plain-text coordinate system matches ``readComposerText``: contenteditable
 * chips are atomic tokens, so inner remove-button / SVG whitespace is ignored.
 */
export function readComposerTextBefore(editor: HTMLElement, range: Range): string {
  const beforeRange = editor.ownerDocument.createRange();
  beforeRange.selectNodeContents(editor);
  beforeRange.setEnd(range.endContainer, range.endOffset);
  return composerNodeText(beforeRange.cloneContents());
}

/**
 * Materialize selected Skill chips at the front of the outgoing message.
 *
 * Model-facing prompts use a stable ``skill marker + user query`` shape even
 * when the chip was inserted at the caret or recovered from a selected Skill
 * that the editor DOM did not render.
 */
export function materializeComposerSkills(
  content: string,
  selectedSkills: readonly string[],
): string {
  const skills = [...new Set(selectedSkills.map((name) => name.trim()).filter(Boolean))];
  if (skills.length === 0) return content;
  let remainder = content;
  for (const skill of skills) {
    remainder = remainder.split(`{{skill:${skill}}}`).join('');
  }
  return `${skills.map((skill) => `{{skill:${skill}}}`).join('')}${remainder}`;
}

export function replaceComposerDraftText(editor: HTMLElement, text: string): void {
  editor.textContent = text;
}

/** Capture skill locations in the same plain-text coordinate system as inputValue. */
export function readComposerSkillPositions(editor: HTMLElement): { name: string; offset: number }[] {
  const positions: { name: string; offset: number }[] = [];
  let offset = 0;
  const visit = (node: Node) => {
    if (node.nodeType === 1 && (node as HTMLElement).dataset.skill) {
      positions.push({ name: (node as HTMLElement).dataset.skill!, offset });
    } else if (node.nodeType === 1 && (node as HTMLElement).getAttribute('contenteditable') !== 'false') {
      node.childNodes.forEach(visit);
      return;
    }
    offset += composerNodeText(node).length;
  };
  editor.childNodes.forEach(visit);
  return positions;
}

/**
 * Move a range start to a plain-text offset, ignoring chip internals and
 * zero-width caret spacers. Coordinates match ``readComposerText``.
 */
export function setComposerRangeStartByTextOffset(
  range: Range,
  editor: HTMLElement,
  offset: number,
): void {
  let remaining = Math.max(0, offset);
  const nodes: Node[] = [];
  const visit = (node: Node) => {
    if (node.nodeType === 1 && (node as HTMLElement).getAttribute('contenteditable') !== 'false') {
      node.childNodes.forEach(visit);
    } else {
      nodes.push(node);
    }
  };
  editor.childNodes.forEach(visit);
  let lastNode: Node | null = null;
  for (const node of nodes) {
    const text = composerNodeText(node);
    if (!text.length) continue;
    if (remaining < text.length) {
      if (node.nodeType === 3) {
        const raw = node.textContent || '';
        let index = 0;
        let count = 0;
        while (index < raw.length && count < remaining) {
          if (raw[index] !== '\u200B' && raw[index] !== '\uFEFF') count += 1;
          index += 1;
        }
        range.setStart(node, index);
      } else if (remaining === 0) {
        range.setStartBefore(node);
      } else {
        range.setStartAfter(node);
      }
      return;
    }
    remaining -= text.length;
    lastNode = node;
  }
  if (lastNode) {
    range.setStartAfter(lastNode);
    return;
  }
  range.selectNodeContents(editor);
  range.collapse(false);
}

/** Restore at a text offset, ignoring skill chips and caret spacer characters. */
export function createComposerSkillRange(editor: HTMLElement, offset: number): Range {
  const range = editor.ownerDocument.createRange();
  setComposerRangeStartByTextOffset(range, editor, offset);
  range.collapse(true);
  return range;
}
