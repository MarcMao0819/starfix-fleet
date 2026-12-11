# Installer supplies the target volume as its third argument.
volume="${3:?missing target volume}"
case "$volume" in /*) ;; *) exit 1 ;; esac
app="${volume%/}/Applications/Starfix.app"
if [ -L "${volume%/}/Applications" ] || [ -L "$app" ]; then
    echo '安装路径指向了链接，请检查应用程序位置。' >&2
    exit 1
fi

as_console_user() {
    local uid
    uid="$(/usr/bin/stat -f %u /dev/console)" || return 1
    [ "$uid" -ge 501 ] || return 1
    if [ "$(/usr/bin/id -u)" = "$uid" ]; then
        "$@"
    else
        /bin/launchctl asuser "$uid" /usr/bin/sudo -n -H -u "#$uid" -- "$@"
    fi
}
