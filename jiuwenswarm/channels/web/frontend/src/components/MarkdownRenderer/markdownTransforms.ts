interface OpenFence {
  character: '`' | '~';
  length: number;
}

function getOpeningFence(line: string): OpenFence | null {
  const match = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
  if (!match) return null;
  if (match[1][0] === '`' && match[2].includes('`')) return null;
  return {
    character: match[1][0] as OpenFence['character'],
    length: match[1].length,
  };
}

function isClosingFence(line: string, fence: OpenFence): boolean {
  const pattern = new RegExp(`^ {0,3}\\${fence.character}{${fence.length},}\\s*$`);
  return pattern.test(line);
}

function isEscapedPipe(text: string, index: number): boolean {
  let backslashes = 0;
  for (let cursor = index - 1; cursor >= 0 && text[cursor] === '\\'; cursor -= 1) {
    backslashes += 1;
  }
  return backslashes % 2 === 1;
}

function structuralPipeIndexes(text: string): number[] {
  const indexes: number[] = [];
  for (let index = 0; index < text.length; index += 1) {
    if (text[index] === '|' && !isEscapedPipe(text, index)) indexes.push(index);
  }
  return indexes;
}

function allPipeIndexes(text: string): number[] {
  const indexes: number[] = [];
  for (let index = 0; index < text.length; index += 1) {
    if (text[index] === '|') indexes.push(index);
  }
  return indexes;
}

function splitCollapsedTableRows(line: string, allowEscapedBoundaries: boolean): string[] {
  const rows: string[] = [];
  const pipeIndexes = allowEscapedBoundaries ? allPipeIndexes(line) : structuralPipeIndexes(line);
  let rowStart = 0;

  for (let index = 0; index < pipeIndexes.length - 1; index += 1) {
    const boundaryStart = pipeIndexes[index];
    const boundaryEnd = pipeIndexes[index + 1];
    if (allowEscapedBoundaries && isEscapedPipe(line, boundaryEnd)) continue;
    if (!/^\s*$/.test(line.slice(boundaryStart + 1, boundaryEnd))) continue;
    // An escaped pipe is content whenever a structural pipe can still close its
    // row: either the structural pipe right after it starts a boundary of its
    // own, or it is the last pipe of the line.
    if (allowEscapedBoundaries && isEscapedPipe(line, boundaryStart)) {
      const nextPipe = pipeIndexes[index + 2];
      const nextIsBoundary = nextPipe !== undefined
        && !isEscapedPipe(line, nextPipe)
        && /^\s*$/.test(line.slice(boundaryEnd + 1, nextPipe));
      if (nextIsBoundary || nextPipe === undefined) continue;
    }
    rows.push(line.slice(rowStart, boundaryStart + 1));
    rowStart = boundaryEnd;
    // Skip the closing pipe of this boundary so it cannot open the next one.
    index += 1;
  }

  rows.push(line.slice(rowStart));
  return rows;
}

function getTableCells(row: string): string[] {
  const content = row.slice(1, -1);
  const cells: string[] = [];
  let cellStart = 0;

  for (const pipeIndex of structuralPipeIndexes(content)) {
    cells.push(content.slice(cellStart, pipeIndex).trim());
    cellStart = pipeIndex + 1;
  }

  cells.push(content.slice(cellStart).trim());
  return cells;
}

function isDelimiterRow(cells: string[]): boolean {
  return cells.length > 0 && cells.every(cell => /^:?-{3,}:?$/.test(cell));
}

function isValidCollapsedTable(rows: string[]): boolean {
  if (rows.length < 3) return false;
  const cellsByRow = rows.map(getTableCells);
  const columnCount = cellsByRow[0].length;
  return columnCount > 0
    && cellsByRow.every(cells => cells.length === columnCount)
    && isDelimiterRow(cellsByRow[1]);
}

function repairCollapsedTableLine(line: string): string | null {
  const lineMatch = /^( {0,3})(\|.*\|)\s*$/.exec(line);
  if (!lineMatch || !/\|\s*\|/.test(lineMatch[2])) return null;

  const indent = lineMatch[1];
  // Prefer boundaries between structural pipes; an escaped pipe can also end a
  // row, but only when no structural-pipe split yields a valid table.
  let rows = splitCollapsedTableRows(lineMatch[2], false);
  if (!isValidCollapsedTable(rows)) rows = splitCollapsedTableRows(lineMatch[2], true);
  if (!isValidCollapsedTable(rows)) return null;

  return rows.map(row => `${indent}${row}`).join('\n');
}

/** Restores collapsed GFM table rows without changing fenced code or table-like prose. */
export function repairCollapsedGfmTables(content: string): string {
  if (!/\|\s*\|/.test(content)) return content;

  let openFence: OpenFence | null = null;
  return content.replace(/[^\r\n]*(?:\r\n|\n|\r|$)/g, lineWithEnding => {
    if (!lineWithEnding) return '';

    const endingMatch = /(\r\n|\n|\r)$/.exec(lineWithEnding);
    const ending = endingMatch?.[0] ?? '';
    const line = ending ? lineWithEnding.slice(0, -ending.length) : lineWithEnding;

    if (openFence) {
      if (isClosingFence(line, openFence)) openFence = null;
      return lineWithEnding;
    }

    const nextFence = getOpeningFence(line);
    if (nextFence) {
      openFence = nextFence;
      return lineWithEnding;
    }

    const repaired = repairCollapsedTableLine(line);
    const repairedWithOriginalLineEndings = repaired?.replace(/\n/g, ending || '\n');
    return `${repairedWithOriginalLineEndings ?? line}${ending}`;
  });
}
