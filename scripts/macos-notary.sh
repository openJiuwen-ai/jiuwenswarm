# A completed submission may still be Invalid. Only Accepted has a staple ticket.
submit_for_notarization() {
    local report status submission_id
    report="$(xcrun notarytool submit "$1" --keychain-profile "$2" --wait --output-format json)" || {
        printf '%s\n' "$report" >&2
        return 1
    }
    printf '%s\n' "$report"
    status="$(plutil -extract status raw -o - - <<< "$report")" || return 1
    if [[ "$status" != Accepted ]]; then
        submission_id="$(plutil -extract id raw -o - - <<< "$report")" || return 1
        xcrun notarytool log "$submission_id" --keychain-profile "$2" >&2
        return 1
    fi
}
