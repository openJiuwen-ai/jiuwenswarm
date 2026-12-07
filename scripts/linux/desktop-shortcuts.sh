# Appended to postinst and postrm so removal also works after unpacked files are gone.
getent passwd | while IFS=: read -r user password uid gid gecos home shell; do
    case "$home" in /home/*) ;; *) continue ;; esac
    [ "$uid" -ge 1000 ] && [ "$uid" -ne 65534 ] || continue
    # Read user-controlled paths and modify files with the desktop owner's privileges.
    runuser -u "$user" -- /bin/sh -s -- "$1" "$home" "$entry" /usr/share/applications <<'SHORTCUT' || :
action=$1
home=$2
entry=$3
applications=$4
marker="X-Package-Shortcut=$entry"
# Records that this user already received the shortcut, so a shortcut the user
# deleted is not recreated by upgrades. Removing the package clears it.
stamp="$home/.local/share/desktop-shortcuts/$entry"
dir=$(sed -n 's/^XDG_DESKTOP_DIR="\(.*\)"$/\1/p' "$home/.config/user-dirs.dirs" 2>/dev/null)
case "$dir" in
    '$HOME/'*) dir="$home/${dir#*/}" ;;
    /*) ;;
    *) dir= ;;
esac
case "$action" in
    configure)
        [ -e "$stamp" ] && exit 0
        for desktop in "$dir" "$home/Desktop" "$home/桌面"; do
            [ -n "$desktop" ] && [ -d "$desktop" ] || continue
            target="$desktop/$entry"
            if [ ! -e "$target" ] && [ ! -L "$target" ]; then
                { cat "$applications/$entry" && printf '%s\n' "$marker"; } > "$target" &&
                    chmod 755 "$target"
            fi
            # Without a desktop directory nothing is stamped, so a later upgrade
            # still offers the shortcut once the directory exists.
            mkdir -p "${stamp%/*}" && : > "$stamp"
            exit 0
        done ;;
    # Only remove the shortcut this package created, never a user's own file.
    # Every candidate is checked: the user may have moved the desktop directory
    # since installation.
    remove|purge)
        for desktop in "$dir" "$home/Desktop" "$home/桌面"; do
            [ -n "$desktop" ] || continue
            target="$desktop/$entry"
            if [ -f "$target" ] && [ ! -L "$target" ] && grep -qxF "$marker" "$target"; then
                rm -f -- "$target"
            fi
        done
        rm -f -- "$stamp" ;;
esac
SHORTCUT
done
exit 0
