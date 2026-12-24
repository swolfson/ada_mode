
#!/bin/sh
# Launch the toddler app in its own bare X session (no desktop, no window manager).
#
# Run this from a text console (Ctrl+Alt+F3, log in), NOT from inside your
# normal desktop session:   ./start-kiosk.sh
#
# When you exit the app (Ctrl+Shift+Alt+Q), the X session ends and you're back
# at the text console.

DIR="$(cd "$(dirname "$0")" && pwd)"

if [ -n "$1" ] && [ "$1" = "--inner" ]; then
    # --- runs inside the bare X session ---
    xset s off -dpms s noblank 2>/dev/null     # no screen blanking
    setxkbmap -option srvrkeys:none 2>/dev/null  # disable Ctrl+Alt+Fn VT switching
    setxkbmap -option terminate:none 2>/dev/null
    exec python3 "$DIR/toddler_keys.py" --kiosk
fi

exec xinit "$0" --inner -- :9 -nolisten tcp -novtswitch
