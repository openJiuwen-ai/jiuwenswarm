# Shipping system plugins with an application

The application installs built-in plugins on first launch and keeps them enabled. The management page and `/extension query` show only ordinary system plugins. Built-in in-page (WebUI) plugins are the exception: open **Extensions → My Extensions → Plugins** to view their details or switch them off, and they stay off after a restart. The switch is kept in the `extensions.builtin_webui_disabled` list of the user configuration.

## Configure a release

1. Place each built-in plugin in its own directory under `jiuwenswarm/resources/builtin_extension_pks/`, with a root `manifest.json` and runnable files. Existing ZIPs are supported. Ship only one copy of each plugin. An embedding application can set `EXTENSION_BUILTIN_DIR` before startup to add a second directory. Only top-level ZIP files in that directory are installed.
2. To replace a shipped plugin, add the replacement to the second directory and set `EXTENSION_BUILTIN_EXCLUDE` to the original package's outer `package.id`. Separate IDs with commas. Use `*` to skip all shipped packages. Exclusions apply to whole bundles.
3. Exit the application and all services, then start it again. The application reuses intact copies and installs changed files even when the version stays the same.

When shipping a source directory, keep runtime assets outside `node_modules`, `.venv`, and `.git`. The application skips these directories at any depth, along with `.env` and `.env.*` files. Check prebuilt ZIP contents before distributing them.

**Local development** — For example, check in `builtin_extension_pks/login/manifest.json` and `login/assets/index.js`. Restart all services after editing the script. JiuwenSwarm recomputes the directory digest and refreshes the installed copy. WebUI plugins must include browser-ready files.

**Release builds** — Wheel, Windows, macOS and HarmonyOS builds record directory digests in `resources/build-metadata.json`. Rebuild the backend resources after a plugin change. If a digest is missing or invalid, startup computes it from the source files.

For example, a launcher can replace the shipped `login` plugin without requiring users to configure their environment.

```python
os.environ["EXTENSION_BUILTIN_DIR"] = str(app_dir / "packages")
os.environ["EXTENSION_BUILTIN_EXCLUDE"] = "login"
```

If built-in IDs still overlap, including bundle members, services start and the page displays a blocking dialog. Correct the packages or exclusions and restart all services. Built-in plugins can depend only on other available built-in plugins.

## Upgrading an existing installation

- Ordinary plugins retain their versions and switches. New plugins are enabled by default. To install manually, extract the files to `~/.jiuwenswarm/extension_pkgs/<id>/<version>/` and restart all services.
- If a legacy version selection or conflict file is malformed, the application keeps the file and logs a warning. Review your selected versions and pending conflicts after upgrading.
- The application removes extra plugin copies from `~/.jiuwenswarm/builtin_extension_pkgs/`. Keep ordinary plugins outside that directory.
- If an existing ordinary plugin shares an ID with a built-in plugin, only the built-in plugin runs. You can uninstall the ordinary copy. Choose a different ID before installing a new copy.
