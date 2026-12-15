#!/usr/bin/env bash
# Stage desktop integration for the Linux Electron package.
set -eu
stage=$1
prefix=/opt/$2
entry=$4.desktop
here=$(dirname "$0")
# The launcher's default target is the package executable name.
sed "s#\"\$app_dir/workswarm\"#\"\$app_dir/$3\"#" "$here/workswarm-launcher.sh" > "$stage$prefix/launch"
grep -qF "exec \"\$app_dir/$3\"" "$stage$prefix/launch"
chmod 755 "$stage$prefix/launch"
ln -sfn "../..$prefix/launch" "$stage/usr/bin/$3"
cat > "$stage/usr/share/applications/$entry" <<DESKTOP
[Desktop Entry]
Type=Application
Name=$2
Exec=/usr/bin/$3
Icon=$5
Terminal=false
Categories=Office;
StartupWMClass=jiuwenswarm-electron
DESKTOP

# Electron's setuid sandbox ships as package metadata (root:root through
# dpkg-deb --root-owner-group): dpkg then honours a local dpkg-statoverride,
# which a postinst chmod would undo on every upgrade.
chmod 4755 "$stage$prefix/chrome-sandbox"
cat > "$stage/DEBIAN/postinst" <<'POSTINST'
#!/bin/sh
[ "$1" = configure ] || exit 0
POSTINST
cat > "$stage/DEBIAN/postrm" <<'POSTRM'
#!/bin/sh
case "$1" in remove|purge) ;; *) exit 0 ;; esac
POSTRM
for script in postinst postrm; do
    path="$stage/DEBIAN/$script"
    printf 'entry="%s"\n' "$entry" >> "$path"
    cat "$here/desktop-shortcuts.sh" >> "$path"
    chmod 755 "$path"
done
