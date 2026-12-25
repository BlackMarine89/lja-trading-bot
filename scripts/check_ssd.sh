#!/bin/bash
# Monitor SSD External — alert kalau hilang
SSD_PATH="${SSD_PATH:-/Volumes/External}"

if [ -d "$SSD_PATH" ]; then
    # SSD ada — cek usage
    USAGE=$(df -h "$SSD_PATH" 2>/dev/null | tail -1 | awk '{print $5}')
    FREE=$(df -h "$SSD_PATH" 2>/dev/null | tail -1 | awk '{print $4}')
    echo "OK: SSD External mounted, usage=$USAGE free=$FREE"
    exit 0
else
    echo "ALERT: SSD External TIDAK TERDETEKSI!"
    echo ""
    echo "Yang terdampak:"
    echo "  - ~/Downloads (symlink)"
    echo "  - ~/Documents (symlink)"
    echo "  - Claude app data (symlink)"
    echo "  - Cursor app data (symlink)"
    echo ""
    echo "Yang AMAN:"
    echo "  - Bot trading (di internal disk)"
    echo "  - Ollama (di internal disk)"
    echo "  - Semua service launchd"
    echo ""
    echo "Solusi:"
    echo "  1. Cabut pasang kabel USB dock"
    echo "  2. Cabut pasang power dock Ugreen"
    echo "  3. Cabut pasang SSD dari dock"
    echo "  4. Kalau masih tidak muncul, colok SSD langsung ke Mac Mini"
    exit 1
fi