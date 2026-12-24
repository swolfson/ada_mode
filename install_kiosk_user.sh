#!/bin/sh
# Create a locked-down user, named after your child, whose entire desktop session is the toddler app.
#
#   sudo ./install-kiosk-user.sh Emma                      install; "Emma" appears at the login screen
#   sudo ./install-kiosk-user.sh Emma --autologin          ...and boot straight into it (LightDM / SDDM)
#   sudo ./install-kiosk-user.sh Emma --uninstall          remove it (add --delete-user to drop the account)
#   sudo ./install-kiosk-user.sh                           no name given: it asks
#
# Needs Xorg (the kiosk runs as a bare X session: no desktop, panel or window manager).
set -eu

APP_DIR=/opt/toddler-keys
SRC="$(cd "$(dirname "$0")" && pwd)"
MARKER=.toddler-kiosk-user

[ "$(id -u)" -eq 0 ] || { echo "Please run with sudo." >&2; exit 1; }

NAME=""
MODE=install
AUTOLOGIN=0
DELETE_USER=0
for arg in "$@"; do
    case "$arg" in
        --autologin)   AUTOLOGIN=1 ;;
        --uninstall)   MODE=uninstall ;;
        --delete-user) DELETE_USER=1 ;;
        -*) echo "Unknown option: $arg" >&2; exit 1 ;;
        *)  if [ -z "$NAME" ]; then NAME="$arg"; else NAME="$NAME $arg"; fi ;;
    esac
done

if [ -z "$NAME" ]; then
    if [ -t 0 ]; then
        printf "Child's name: "
        read -r NAME
    fi
    [ -n "$NAME" ] || { echo "Usage: sudo $0 NAME [--autologin | --uninstall [--delete-user]]" >&2; exit 1; }
fi

# "Emma" -> login name "emma"; the name as typed is kept as the display name.
DISPLAY_NAME="$(printf '%s' "$NAME" | tr -d ':,\n')"
KIOSK_USER="$(printf '%s' "$NAME" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-' | cut -c1-32)"
case "$KIOSK_USER" in
    [a-z]*) ;;
    *) echo "Couldn't make a login name from '$NAME'. Use a name that starts with a letter (a-z)." >&2; exit 1 ;;
esac

SESSION_NAME="kiosk-$KIOSK_USER"
XSESSION_FILE="/usr/share/xsessions/$SESSION_NAME.desktop"
ACCOUNTS_FILE="/var/lib/AccountsService/users/$KIOSK_USER"
LIGHTDM_CONF=/etc/lightdm/lightdm.conf.d/50-toddler-kiosk.conf
SDDM_CONF=/etc/sddm.conf.d/50-toddler-kiosk.conf

user_home() { getent passwd "$KIOSK_USER" | cut -d: -f6; }

# Never touch an account this script didn't create (e.g. a real user who shares the name).
if id "$KIOSK_USER" >/dev/null 2>&1 && [ ! -f "$(user_home)/$MARKER" ]; then
    echo "A user named '$KIOSK_USER' already exists and wasn't created by this script. Refusing to change it." >&2
    exit 1
fi

# ---------------------------------------------------------------- uninstall
if [ "$MODE" = uninstall ]; then
    rm -f "$XSESSION_FILE" "$ACCOUNTS_FILE"
    for f in "$LIGHTDM_CONF" "$SDDM_CONF"; do
        if [ -f "$f" ] && grep -q "$KIOSK_USER" "$f"; then rm -f "$f"; fi
    done
    if [ "$DELETE_USER" = 1 ] && id "$KIOSK_USER" >/dev/null 2>&1; then
        userdel -r "$KIOSK_USER" 2>/dev/null || true
    fi
    # Remove the shared app files once no kiosk session is left.
    if ! ls /usr/share/xsessions/kiosk-*.desktop >/dev/null 2>&1; then rm -rf "$APP_DIR"; fi
    echo "Removed '$KIOSK_USER'. (If you enabled GDM autologin by hand, undo it in /etc/gdm3/custom.conf.)"
    exit 0
fi

# ------------------------------------------------------------------ install
[ -f "$SRC/toddler_keys.py" ] || { echo "toddler_keys.py must be in the same folder as this script." >&2; exit 1; }
grep -q -- '--kiosk' "$SRC/toddler_keys.py" || { echo "This toddler_keys.py is an older version (no --kiosk mode). Download the latest one and put it next to this script." >&2; exit 1; }
python3 -c "import tkinter" 2>/dev/null || echo "WARNING: python3 tkinter is missing (apt install python3-tk / dnf install python3-tkinter)."
command -v xset >/dev/null 2>&1 || echo "WARNING: xset not found (apt install x11-xserver-utils); screen may blank."
command -v setxkbmap >/dev/null 2>&1 || echo "WARNING: setxkbmap not found (apt install x11-xkb-utils)."

# 1. App files: owned by root, so the kiosk user can't modify them.
install -d -m 755 "$APP_DIR"
install -m 644 "$SRC/toddler_keys.py" "$APP_DIR/toddler_keys.py"

# 2. The session script: the only thing that runs when the kiosk user logs in.
cat > "$APP_DIR/session.sh" <<'EOF'
#!/bin/sh
xset s off -dpms s noblank 2>/dev/null            # never blank the screen
command -v xrandr >/dev/null 2>&1 && xrandr --auto 2>/dev/null   # use each monitor's best mode (e.g. 4K)
setxkbmap -option srvrkeys:none 2>/dev/null       # disable Ctrl+Alt+Fn console switching
# Restart the app if it ever crashes. Exit code 0 (the parent's Ctrl+Shift+Alt+Q)
# ends the session and returns to the login screen.
until python3 /opt/toddler-keys/toddler_keys.py --kiosk; do
    sleep 1
done
EOF
chmod 755 "$APP_DIR/session.sh"

# 3. Register it as a login session.
mkdir -p "$(dirname "$XSESSION_FILE")"
cat > "$XSESSION_FILE" <<EOF
[Desktop Entry]
Name=$DISPLAY_NAME's Keyboard
Comment=Just the toddler keyboard app
Exec=$APP_DIR/session.sh
Type=Application
EOF

# 4. The user: empty password (just press Enter at the login screen), no sudo, home dir only.
#    A *locked* password would stop anyone logging in from the greeter, and some
#    greeters hide locked accounts from the user list entirely.
if ! id "$KIOSK_USER" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash --comment "$DISPLAY_NAME" "$KIOSK_USER"
    touch "$(user_home)/$MARKER"
fi
passwd -d "$KIOSK_USER" >/dev/null
for g in audio video; do
    if getent group "$g" >/dev/null; then usermod -aG "$g" "$KIOSK_USER" || true; fi
done

# 5. Make the login screen default this user to the kiosk session.
mkdir -p "$(dirname "$ACCOUNTS_FILE")"
cat > "$ACCOUNTS_FILE" <<EOF
[User]
Session=$SESSION_NAME
XSession=$SESSION_NAME
SystemAccount=false
EOF

# Make the login screen notice the new account right away.
if command -v systemctl >/dev/null 2>&1; then systemctl try-restart accounts-daemon 2>/dev/null || true; fi

# 6. Optional autologin.
if [ "$AUTOLOGIN" = 1 ]; then
    if [ -d /etc/lightdm ]; then
        mkdir -p /etc/lightdm/lightdm.conf.d
        cat > "$LIGHTDM_CONF" <<EOF
[Seat:*]
autologin-user=$KIOSK_USER
autologin-session=$SESSION_NAME
EOF
        echo "LightDM autologin configured."
    elif [ -d /etc/sddm.conf.d ] || command -v sddm >/dev/null 2>&1; then
        mkdir -p /etc/sddm.conf.d
        cat > "$SDDM_CONF" <<EOF
[Autologin]
User=$KIOSK_USER
Session=$SESSION_NAME.desktop
EOF
        echo "SDDM autologin configured."
    elif [ -f /etc/gdm3/custom.conf ] || [ -f /etc/gdm/custom.conf ]; then
        echo "GDM detected. Add these two lines under [daemon] in /etc/gdm3/custom.conf (or /etc/gdm/custom.conf):"
        echo "    AutomaticLoginEnable=true"
        echo "    AutomaticLogin=$KIOSK_USER"
    else
        echo "Couldn't detect your login manager; skipping autologin."
    fi
fi

echo
echo "Done. User '$KIOSK_USER' ($DISPLAY_NAME) now boots into nothing but the app."
echo "Log out of your own account and pick '$DISPLAY_NAME' at the login screen (leave the password blank and press Enter)."
echo "To leave the kiosk: hold Ctrl+Shift+Alt and press Q."
