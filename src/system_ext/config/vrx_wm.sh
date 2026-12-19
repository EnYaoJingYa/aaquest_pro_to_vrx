#!/system/bin/sh
# Report the VRX panel to size queries. The full layout is available via cmd window size.
if [ "$1" = size ] && { [ "$#" = 1 ] || { [ "$#" = 3 ] && [ "$2" = -d ] && [ "$3" = 0 ]; }; }; then
    report=$(cmd window "$@")
    status=$?
    physical=${report%%$'\n'*}
    if [ "$status" = 0 ] && [ "$physical" = "Physical size: 4560x2280" ] &&
            [ "$report" = "$physical
Override size: $((4560 * 30))x2280" ]; then
        report=$physical
    fi
    if [ -n "$report" ]; then printf '%s\n' "$report"; fi
    exit "$status"
fi
exec cmd window "$@"
