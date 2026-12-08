# Windows native DLLs

Native sources and package resources share this directory. The DLLs remain
independent and retain their existing behavior.

```text
native/
  jiuwen_softdelete.dll                 # soft-delete artifact
  jiuwen_runtime_guard.dll              # runtime permission Guard artifact
  jiuwen_runtime_guard.manifest.json    # Guard integrity/protocol manifest
  softdelete/                          # soft-delete sources and build script
  dll_guard/                           # Guard sources, build script and MinHook license
    build/                             # ignored compiler cache and test client
```

- Soft-delete: [build instructions](softdelete/BUILD.md), `softdelete/build_softdelete.bat`
  (MSVC and external Detours).
- Guard: [build instructions](dll_guard/README.md), `dll_guard/build.ps1`
  (MSVC + Windows SDK, and the existing vendored MinHook).

Both release DLLs and the Guard manifest are versioned with the sources. When
native code changes, rebuild and verify its artifacts, then commit the source,
DLL and manifest updates together. Fresh checkouts can package these artifacts
without a native compiler.

Each build writes only its own DLL. The test client and compiler caches are not
runtime package resources. Application packaging uses prebuilt artifacts and does
not invoke either native build. The Windows PyInstaller spec validates the Guard
DLL and manifest (protocol, x64 PE architecture and SHA256), then collects them
unchanged; missing or invalid artifacts stop packaging. Swarm's frozen installer relocates both DLL resources
to `jiuwenbox_native/native`, preserving the existing soft-delete layout without
creating a physical `jiuwenbox` directory that shadows the packaged Python module.
Python packages and the frozen bundle select release resources explicitly, not
`native/*.dll` or the entire native source tree. Temporary DLLs, linker outputs
and compiler caches are excluded. The Windows spec validates the collected Guard
DLL/manifest again after freezing, without changing either artifact.

Sharing the directory does not start Box or enable soft-delete. Guard selection
remains `sandbox.enabled: true` with `sandbox.startup_mode: dll`; the Guard DLL is
loaded into its owned task process, with its separate runtime approval protocol.
