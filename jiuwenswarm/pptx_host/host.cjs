'use strict'

const { existsSync, mkdirSync } = require('node:fs')
const { homedir, tmpdir } = require('node:os')
const { join } = require('node:path')

const runtime = join(homedir(), '.jiuwenswarm', 'pptx', 'host', 'runtime')
if (!existsSync(join(runtime, 'mcp.cjs'))) {
  throw new Error(`pptx host runtime is missing: ${runtime}`)
}
const { NativeSlidesWorkspace } = require(join(runtime, 'index.cjs'))
const { NodeStableDocumentSource, OsDocumentOwnershipGuard } = require(join(runtime, 'node.cjs'))
const { FileWorkspacePersistenceFactory } = require(join(runtime, 'persistence.cjs'))
const { LiveMcpSessionAdapter, startLivePptxMcpServer } = require(join(runtime, 'mcp.cjs'))

const ACTOR = {
  kind: 'human',
  actorId: 'jiuwen-pptx-host',
  permissions: new Set(['read', 'write', 'save', 'manage-views']),
}

async function main() {
  const token = process.env.OFFICE_CLAW_PPTX_PROCESS_TOKEN || ''
  if (Buffer.byteLength(token) < 32) {
    throw new Error('pptx host requires OFFICE_CLAW_PPTX_PROCESS_TOKEN')
  }
  const port = Number(process.env.RELAY_PPTX_MCP_PORT || 27201)
  const root = join(tmpdir(), 'jiuwen-pptx-host', String(process.pid))
  mkdirSync(join(root, 'recovery'), { recursive: true })
  mkdirSync(join(root, 'locks'), { recursive: true })
  const source = new NodeStableDocumentSource()
  const ownership = new OsDocumentOwnershipGuard({ lockDirectory: join(root, 'locks') })
  const workspace = new NativeSlidesWorkspace({
    source,
    ownership,
    persistenceFactory: new FileWorkspacePersistenceFactory({
      rootDirectory: join(root, 'recovery'),
      ownership,
    }),
  })

  async function openCopy(workingPath) {
    const opened = await workspace.open(ACTOR, { path: workingPath, fitWidthPx: 1280 })
    return {
      sourceAccessToken: opened.accessToken,
      documentId: opened.documentId,
      workingPath,
      surface: { webContentsId: 0, viewEpoch: 'node-host' },
    }
  }

  const handle = await startLivePptxMcpServer({
    adapter: new LiveMcpSessionAdapter({ workspace }),
    processToken: token,
    resolveSourceAccessToken: () => undefined,
    openPptxCopy: (workingPath) => openCopy(workingPath),
    switchPptxCopy: async (workingPath, _context, hooks) => {
      const opened = await openCopy(workingPath)
      await hooks.prepare(opened)
      hooks.enterCommit()
      hooks.commit()
      return opened
    },
    authMode: 'capability',
    port,
  })
  console.log(`pptx-host ready ${handle.url}`)
}

main().catch((error) => {
  console.error(error && error.stack ? error.stack : error)
  process.exit(1)
})
