#!/bin/sh
# Keep in sync with createMainWindow in electron/main.cjs; allow for native decorations.
min_width=1100
min_height=720
title_bar=40

# Prints "width height" of the space the window can use on the primary monitor.
work_area() {
    desktop=$(xprop -root _NET_CURRENT_DESKTOP 2>/dev/null | awk -F'= ' '$2 ~ /^[0-9]+$/ {print $2}')
    # _NET_WORKAREA spans the whole virtual screen (every monitor, minus panels).
    workarea=$(xprop -root _NET_WORKAREA 2>/dev/null | LC_ALL=C awk -F' = ' -v d="${desktop:-0}" '
        NF == 2 {
            n = split($2, a, /, */); i = 4*d + 1
            if (i+3 <= n && a[i] ~ /^[0-9]+$/ && a[i+1] ~ /^[0-9]+$/ && a[i+2] ~ /^[0-9]+$/ && a[i+3] ~ /^[0-9]+$/ \
                && a[i+2]+0 > 0 && a[i+3]+0 > 0)
                print a[i], a[i+1], a[i+2], a[i+3]
        }')
    monitor=$(xrandr --current 2>/dev/null | LC_ALL=C awk '
        $2 == "connected" {
            for (i=3; i<=NF; i++) if ($i ~ /^[0-9]+x[0-9]+[+-][0-9]+[+-][0-9]+$/) {
                split($i, a, /[x+-]/)
                if (a[1]+0 > 0 && a[2]+0 > 0) {
                    if ($3 == "primary") { print a[3], a[4], a[1], a[2]; primary=1; exit }
                    if (!first) first=a[3] " " a[4] " " a[1] " " a[2]
                }
            }
        }
        END { if (!primary && first) print first }')
    if [ -n "$workarea" ] || [ -n "$monitor" ]; then
        # Clip the work area to the primary monitor; either alone is used as is.
        LC_ALL=C awk -v w="$workarea" -v m="$monitor" 'BEGIN {
            nw = split(w, a, " "); nm = split(m, b, " ")
            if (nw == 4 && nm == 4) {
                left = (a[1] > b[1]) ? a[1] : b[1]; top = (a[2] > b[2]) ? a[2] : b[2]
                right = (a[1]+a[3] < b[1]+b[3]) ? a[1]+a[3] : b[1]+b[3]
                bottom = (a[2]+a[4] < b[2]+b[4]) ? a[2]+a[4] : b[2]+b[4]
                if (right > left && bottom > top) { print right-left, bottom-top; exit }
                print b[3], b[4]; exit
            }
            if (nw == 4) print a[3], a[4]; else print b[3], b[4]
        }'
        return
    fi
    xdpyinfo 2>/dev/null | LC_ALL=C awk '$1 == "dimensions:" && $2 ~ /^[1-9][0-9]*x[1-9][0-9]*$/ {
        split($2, a, "x"); print a[1], a[2]; exit
    }'
}

positive() {
    LC_ALL=C awk -v n="$1" 'BEGIN {exit !(n ~ /^([0-9]+(\.[0-9]+)?|\.[0-9]+)$/ && n+0 > 0)}'
}

deepin_scale() {
    n=$(gsettings get com.deepin.xsettings scale-factor 2>/dev/null | awk '{print $NF}')
    positive "$n" && printf '%s\n' "$n"
}

desktop_scale() {
    for n in "${GDK_SCALE:-}" "${QT_SCALE_FACTOR:-}"; do
        if positive "$n"; then printf '%s\n' "$n"; return; fi
    done
    if [ "$deepin" = yes ] && deepin_scale; then return; fi
    n=$(xrdb -query 2>/dev/null | LC_ALL=C awk '$1 == "Xft.dpi:" && $2 ~ /^[0-9]+([.][0-9]+)?$/ && $2+0 > 0 {print $2/96; exit}')
    if positive "$n"; then printf '%s\n' "$n"; return; fi
    if [ "$deepin" = no ] && deepin_scale; then return; fi
    printf '1\n'
}

app_dir=$(dirname "$(readlink -f "$0")")
export PATH="$app_dir/resources/node-runtime/bin:$PATH"
deepin=no
case ${XDG_CURRENT_DESKTOP:-} in *[Dd][Ee][Ee][Pp][Ii][Nn]*|*[Dd][Dd][Ee]*) deepin=yes;; esac
wayland=no
if [ "${XDG_SESSION_TYPE:-}" = wayland ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then wayland=yes; fi

decision=auto
ozone_decision=default
ozone=
previous=
for arg do
    if [ "$previous" = --ozone-platform ]; then ozone=$arg; fi
    case "$arg" in
        --force-device-scale-factor|--force-device-scale-factor=*) decision=argument ;;
        --ozone-platform) ozone_decision=argument; ozone= ;;
        --ozone-platform=*) ozone_decision=argument; ozone=${arg#*=} ;;
    esac
    previous=$arg
done
if [ "$ozone_decision" != argument ]; then
    case ${WORKSWARM_OZONE_PLATFORM:-} in
        auto) ozone_decision=auto ;;
        '') if [ "$deepin" = yes ] && [ "$wayland" = yes ] && [ -n "${DISPLAY:-}" ]; then
                ozone_decision=deepin; ozone=x11
            fi ;;
        *) ozone_decision=override; ozone=$WORKSWARM_OZONE_PLATFORM ;;
    esac
fi
factor=
area=
scale=
if [ "$decision" = argument ]; then :
elif [ "${WORKSWARM_SCALE_FACTOR+x}" = x ]; then
    decision=override
    case "$WORKSWARM_SCALE_FACTOR" in
        0|off) decision=disabled ;;
        *) if positive "$WORKSWARM_SCALE_FACTOR"; then factor=$WORKSWARM_SCALE_FACTOR; else decision=invalid-override; fi ;;
    esac
elif [ -z "${DISPLAY:-}" ]; then decision=no-display
else
    area=$(work_area)
    if [ -n "$area" ]; then
        scale=$(desktop_scale)
        shrink_only=no
        if [ "$wayland" = yes ] && [ "$ozone" != x11 ]; then shrink_only=yes; fi
        factor=$(LC_ALL=C awk -v shrink_only="$shrink_only" -v area="$area" -v s="$scale" -v w="$min_width" -v h="$((min_height+title_bar))" 'BEGIN {
            split(area, a, " ")
            if (shrink_only == "yes" && a[1] >= w*s && a[2] >= h*s) exit
            f = int(a[1]*100/w)
            if (int(a[2]*100/h) < f) f = int(a[2]*100/h)
            # Take decimal digits directly so 1.15 does not floor to 1.14.
            split(s, digits, /[.]/)
            scale100 = digits[1]*100 + substr(digits[2] "00", 1, 2)
            if (scale100 < f) f = scale100
            # Omit the flag only when nothing changes: a desktop already at 1x
            # that fits. A higher desktop scale clamped down to 1.00 must still
            # be passed, or Electron would apply the desktop scale itself.
            if (f >= 60 && (f != 100 || scale100 != 100 || shrink_only == "yes")) printf "%.2f", f/100
        }')
    else decision=no-geometry
    fi
fi
if [ -n "$factor" ]; then set -- "--force-device-scale-factor=$factor" "$@"; fi
if [ -n "$ozone" ] && [ "$ozone_decision" != argument ]; then set -- "--ozone-platform=$ozone" "$@"; fi
if [ "$(systemd-detect-virt --vm 2>/dev/null)" = vmware ]; then set -- --disable-gpu "$@"; fi
if [ "${WORKSWARM_LAUNCHER_DEBUG:-}" = 1 ]; then
    printf 'workswarm-launcher: decision=%s area=%s desktop-scale=%s added-factor=%s ozone=%s platform=%s\n' "$decision" "${area:--}" "${scale:--}" "${factor:-none}" "$ozone_decision" "${ozone:-auto}" >&2
fi
exec "$app_dir/workswarm" "$@"
