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
# deleted is not recreated by upgrades. Its content is the path this package
# created, so removal finds it after the desktop directory changes. Removing
# the package clears it.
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
            created=
            if [ ! -e "$target" ] && [ ! -L "$target" ]; then
                if { cat "$applications/$entry" && printf '%s\n' "$marker"; } > "$target" &&
                    chmod 755 "$target"; then
                    created=$target
                else
                    # Leave no partial file and no stamp, so an upgrade retries.
                    rm -f -- "$target"
                    exit 0
                fi
            fi
            # A user's own file of the same name also counts as delivered.
            # Without a desktop directory nothing is stamped, so a later
            # upgrade still offers the shortcut once the directory exists.
            mkdir -p "${stamp%/*}" && printf '%s\n' "$created" > "$stamp"
            exit 0
        done ;;
    # Only remove the shortcut this package created, never a user's own file.
    # Every candidate is checked: the user may have moved the desktop directory
    # since installation.
    remove|purge)
        recorded=
        [ -f "$stamp" ] && [ ! -L "$stamp" ] && recorded=$(head -n 1 "$stamp")
        for target in "$recorded" "${dir:+$dir/$entry}" "$home/Desktop/$entry" "$home/桌面/$entry"; do
            case "$target" in /*) ;; *) continue ;; esac
            if [ -f "$target" ] && [ ! -L "$target" ] && grep -qxF "$marker" "$target"; then
                rm -f -- "$target"
            fi
        done
        rm -f -- "$stamp" ;;
esac
SHORTCUT
done
exit 0
