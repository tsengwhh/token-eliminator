#!/usr/bin/env bash
# Drop this protocol into a consumer repo, or update a copy already there.
#
# Usage:
#   ./install.sh /path/to/consumer            # install or update
#   ./install.sh /path/to/consumer --dry-run  # print what would change, touch nothing
#   ./install.sh /path/to/consumer --sha <rev> # install that commit instead of HEAD (issues/572)
#
# With --sha, every input that ends up in the target is read from <rev> through
# git (the version directory, the hook list, the .protocol.json skeleton), never
# from the working tree, so the pinned SHA and the shipped content agree and a
# dirty working tree is not a reason to refuse.
#
# Materialize the pinned MANIFEST in a shared cache, then mount it into a
# consumer. Migration deletes only files proven identical to its old version.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY_RUN=0
TARGET=""
SHA_ARG=""

die() { printf '%s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --sha) [ $# -ge 2 ] || die "--sha 需要一個 commit"
               SHA_ARG="$2"; shift 2 ;;
        -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
        -*) die "不認得的旗標：$1" ;;
        *)  [ -z "$TARGET" ] || die "只能指定一個目標，已經有 $TARGET"
            TARGET="$1"; shift ;;
    esac
done

# A preview must not create import caches in the source or consumer.
[ "$DRY_RUN" -eq 1 ] && export PYTHONDONTWRITEBYTECODE=1

[ -n "$TARGET" ] || die "用法：$0 <消費者 repo 的路徑> [--dry-run] [--sha <rev>]"
[ -d "$TARGET" ] || die "找不到目錄：$TARGET"
TARGET="$(cd "$TARGET" && pwd)"
[ "$TARGET" != "$HERE" ] || die "目標就是協定 repo 自己。這支腳本是掛載到消費者 repo 的。"
[ -d "$TARGET/.git" ] || die "$TARGET 不是 git repo。掛載需要 Git 版本鎖。補救：git init -b master && git add -A && git commit -m init"

# ---- 執行期依賴：缺什麼一次列完，目標端一個位元組都不動（issues/247）------------
# 缺 `flock` 以前照樣裝完，錯誤要等第一次跑閘門才出現，而且訊息跟依賴無關。
# `--dry-run` 也查：它回答的是「裝下去會不會動」，缺依賴的答案就是不會。
MISSING_DEPS=()
for cmd in python3 git flock timeout rsync; do
    command -v "$cmd" >/dev/null 2>&1 || MISSING_DEPS+=("$cmd")
done
if command -v python3 >/dev/null 2>&1 \
    && ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
    MISSING_DEPS+=("python3>=3.9（zoneinfo；現在是 $(python3 -V 2>&1)）")
fi
if [ "${#MISSING_DEPS[@]}" -gt 0 ]; then
    printf '缺少執行期依賴，沒有動到目標 repo：\n\n' >&2
    printf '  ✗ %s\n' "${MISSING_DEPS[@]}" >&2
    printf '\n  Debian／Ubuntu：apt install util-linux coreutils rsync python3\n' >&2
    printf '  macOS：        brew install flock coreutils rsync python\n' >&2
    printf '                 （coreutils 的 timeout 叫 gtimeout，要自己 alias 或 link 成 timeout）\n' >&2
    printf '\n見 .protocol/docs/agents/install.md〈依賴與平台〉。\n' >&2
    exit 2
fi

# ---- 讀 MANIFEST ------------------------------------------------------------
# 空行與 `#` 開頭丟掉，其餘原樣。目錄以結尾斜線表示，`!` 開頭是排除項。
mapfile -t RAW_ENTRIES < <(grep -vE '^\s*(#|$)' "$HERE/MANIFEST")
[ "${#RAW_ENTRIES[@]}" -gt 0 ] || die "MANIFEST 是空的，這不可能是對的"

ENTRIES=()
EXCLUDES=()
for e in "${RAW_ENTRIES[@]}"; do
    case "$e" in
        '!'*) EXCLUDES+=("${e#!}") ;;
        *)    ENTRIES+=("$e") ;;
    esac
done

for e in "${ENTRIES[@]}"; do
    [ -e "$HERE/$e" ] || die "MANIFEST 列了 $e，但協定 repo 裡沒有這個東西"
done
for e in "${EXCLUDES[@]}"; do
    [ -e "$HERE/$e" ] || die "MANIFEST 排除了 $e，但協定 repo 裡沒有這個東西"
done

# ---- 目標端的未提交變更：擋下來，不要幫他決定 --------------------------------
# 只看要覆寫的那些路徑。消費者在別的地方有未提交的東西不關這支腳本的事。
# ---- 來源端的未提交變更：擋下來，不要讓 .protocol-version 記錯事實 ------------
# 判準比照上面的目標端檢查：只看 MANIFEST 會投放的那些路徑。
# **這裡不能只印一行資訊就照樣投放**——舊版那樣做，而 HEAD 的 SHA 照樣會寫進
# tools/.protocol-version，於是那個 SHA 之後對不上被投放的內容，消費者事後
# 唯一能回答「我裝的是哪一版」的地方就這樣被寫成假的（issues/109）。
# issues/572: with --sha the content comes from that commit through git, so the working tree is irrelevant.
SOURCE_DIRTY=""
[ -n "$SHA_ARG" ] || SOURCE_DIRTY="$(git -C "$HERE" status --porcelain -- "${ENTRIES[@]}" 2>/dev/null)"
if [ -n "$SOURCE_DIRTY" ] && [ "$DRY_RUN" -eq 0 ]; then
    printf '來源端（協定 repo 自己）在 MANIFEST 會投放的路徑上有未提交的變更：\n\n%s\n\n' "$SOURCE_DIRTY" >&2
    printf '拒絕投放：投放出去的內容會對不上等一下要寫進\n' >&2
    printf '.git/session-workflow/version 的那個 HEAD SHA。先在協定 repo commit，再重跑。\n' >&2
    exit 2
fi

# ---- 投放 -------------------------------------------------------------------
if [ -n "$SHA_ARG" ]; then
    # exit 2 and nothing written: the resolution happens before the first write to the target.
    UPSTREAM_SHA="$(git -C "$HERE" rev-parse --verify "$SHA_ARG^{commit}" 2>/dev/null)" \
        || { printf '%s\n' "--sha 解不出 commit：$SHA_ARG（在 $HERE 裡）" >&2; exit 2; }
else
    UPSTREAM_SHA="$(git -C "$HERE" rev-parse HEAD 2>/dev/null || echo unknown)"
fi

printf '協定 repo   %s\n' "$HERE"
printf '上游 commit %s%s\n' "$UPSTREAM_SHA" \
    "$([ -n "$SOURCE_DIRTY" ] && printf ' (工作區不乾淨——投放的不是這個 commit 的內容)')"
printf '目標        %s\n' "$TARGET"
[ "$DRY_RUN" -eq 1 ] && printf '模式        --dry-run，什麼都不會寫\n'
printf '\n'

# ---- 破壞性變更的遷移訊息 ----------------------------------------------------
# `session-workflow/issues/200`: 這支腳本是安裝與更新同一條指令，但對行為變更
# 一個字都不說——消費者只會在下一次跑到那個工具時才看到它忽然拒絕。
#
# 讀的是目標端**現在裝的、即將被遷移的那份拷貝**，不是 `.protocol-version` 記的
# SHA：檔案不存在＝這是第一次安裝，沒有東西要遷移；檔案已經帶著新版的標記＝
# 已經跨過這個邊界，不用再說一次。這個檢查要在下面清理舊投放集
# 之前做。
if [ -f "$TARGET/tools/push_one.sh" ] && ! grep -q '前提查證' "$TARGET/tools/push_one.sh"; then
    cat <<'EOF'
[遷移] push_one.sh 現在要求票有 `## 前提查證` 那一節才能派 implement 棒（issues/196），
       沒有這一節的既有票會 exit 5。批次補上：
         ./.protocol/tools/premise_backfill.sh '<理由>' <票檔...>

EOF
fi

if [ -f "$TARGET/tools/close_ticket.py" ] && \
   grep -q -- "add_argument('--allow-unmerged-branch'" "$TARGET/tools/close_ticket.py"; then
    cat <<'EOF'
[遷移] close_ticket.py 的 `--allow-unmerged-branch` 已經移除（issues/188），
       換成 `--branch-dropped <branch>=<reason>`，一個未併回的 branch 給一個。

EOF
fi

# ---- 固定版本與複製模式遷移（issues/433）----------------------------------
CORE_TOOL="$HERE/tools/internal/protocol_core.py"
if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] materialize %s %s；清理舊投放集（只刪逐位元組相同者）\n' "$HERE" "$UPSTREAM_SHA"
    printf '[dry-run] git rm --cached .protocol；加上 /.protocol；原子替換絕對連結\n'
    printf '[dry-run] lock-write %s %s %s；建立 skill 與 agent 連結\n' "$TARGET" "$UPSTREAM_SHA" "$HERE"
else
    VERSION_DIR="$(python3 "$CORE_TOOL" materialize "$HERE" "$UPSTREAM_SHA")" || die '無法建立協定版本目錄'
fi
OLD_LOCK="$(python3 "$CORE_TOOL" lock-read "$TARGET" 2>&1)"; LOCK_RC=$?
[ "$LOCK_RC" -eq 0 ] || [ "$LOCK_RC" -eq 3 ] || die "$OLD_LOCK"
python3 - "$HERE" "$TARGET" "$DRY_RUN" "$LOCK_RC" "$OLD_LOCK" "$UPSTREAM_SHA" <<'PYCLEAN'
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / 'tools' / 'internal'))
from protocol_core import report_consumer_references, ship_set
here, target = Path(sys.argv[1]), Path(sys.argv[2])
dry = sys.argv[3] == '1'
old = sys.argv[5].splitlines()[0] if sys.argv[4] == '0' and sys.argv[5] else ''
try:
    files = ship_set(str(here), old) if old else None
except subprocess.CalledProcessError:
    files = None
removals = []
retained = []
mounted_links = 0
skipped_directories = set()
core = (target / '.protocol').resolve()
# Report current paths too, without expanding the set eligible for removal.
# issues/572: the commit being installed, not the working tree's HEAD.
current = ship_set(str(here), sys.argv[6])
for rel in sorted(set(files or []) | set(current)):
    path = target / rel
    linked_parent = next((p for p in path.parents
                          if p != target and target in p.parents and p.is_symlink()), None)
    if linked_parent is not None:
        skipped_directories.add(str(linked_parent.relative_to(target)))
        continue
    if not path.exists() and not path.is_symlink():
        continue
    if path.is_symlink() and path.resolve().is_relative_to(core):  # classify-mounted-symlink
        mounted_links += 1
        continue
    if files is None or rel not in files:
        retained.append(f'掛載裡已有同路徑的協定檔，消費者這份沒動：{rel}')
if files is None:
    print('上次投放的版本不明，不刪任何東西：' + sys.argv[5])
else:
    for rel in files:  # migrate-old-ship-set
        path = target / rel
        # Never follow a consumer-owned directory symlink while cleaning.
        if any(p.is_symlink() for p in path.parents if p != target and target in p.parents):
            continue
        if not path.exists() and not path.is_symlink():
            continue
        blob = subprocess.run(['git', '-C', str(here), 'show', f'{old}:{rel}'], capture_output=True)
        same = path.is_file() and not path.is_symlink() and blob.returncode == 0 and path.read_bytes() == blob.stdout
        if same:  # preserve-local-changes
            removals.append(rel)
        else:
            if not (path.is_symlink() and path.resolve().is_relative_to(core)):
                retained.append(f'與上次投放不同，沒有刪：{rel}')
if retained or skipped_directories:
    print('消費者保留：')
    for message in retained:
        print(message)
    for rel in sorted(skipped_directories):
        print(f'symlink 目錄，略過：{rel}')
if mounted_links:
    print(f'指向掛載的 symlink：{mounted_links} 個（預期狀態，略過）')
report_consumer_references(here, target, removals)  # report-before-removal
if files is not None:
    parents = set()
    for rel in removals:
        path = target / rel
        print(f'{"[dry-run] 會移除" if dry else "已移除"}舊投放：{rel}')
        if not dry:
            path.unlink()
            parents.update(p for p in path.parents if p != target and target in p.parents)
    version = target / 'tools/.protocol-version'  # mount-literal: 舊版本鎖的實體位置
    if version.is_file():
        print(f'{"[dry-run] 會移除" if dry else "已移除"}舊版本鎖：tools/.protocol-version')  # mount-literal: 舊版本鎖的歷史位置
        # Keep the legacy pin readable until lock-write records the switch.
    if not dry:
        for directory in sorted(parents, key=lambda p: len(p.parts), reverse=True):
            try:
                directory.rmdir()
            except OSError:
                pass
PYCLEAN
[ $? -eq 0 ] || die '無法清理舊投放'
# ---- 本機 log 與通知設定：只補缺少的忽略規則（issues/409）-----------------
python3 - "$TARGET" "$DRY_RUN" <<'PYIGNORE'
import shlex
import subprocess
import sys
from pathlib import Path

target = Path(sys.argv[1])
dry_run = sys.argv[2] == '1'
ignore = target / '.gitignore'
original = ignore.read_bytes() if ignore.exists() else b''
required = [b'.scratch/rule-hits.log', b'.env.notify', b'/.protocol']
missing = [line for line in required if line not in original.split(b'\n')]
if missing:
    if not dry_run:
        separator = b'\n' if original and not original.endswith(b'\n') else b''
        with ignore.open('ab') as stream:
            stream.write(separator + b'\n'.join(missing) + b'\n')
    action = '[dry-run] 會加上' if dry_run else '加上'
    print(f"{action} .gitignore：{' '.join(line.decode() for line in missing)}")
tracked = subprocess.check_output(['git', '-C', str(target), 'ls-files', '--', '.scratch/rule-hits.log'])
if tracked:
    quoted = shlex.quote(str(target))
    print(f'已追蹤 rule-hits.log，請自行執行：git -C {quoted} rm --cached .scratch/rule-hits.log && git -C {quoted} commit -m "stop tracking rule-hits.log"')
PYIGNORE
[ $? -eq 0 ] || die '無法設定本機檔案的忽略規則'


if [ "$DRY_RUN" -eq 0 ]; then
    git -C "$TARGET" rm --cached -q --ignore-unmatch .protocol || die '無法移除 .protocol 的追蹤'
    # A real directory cannot be atomically replaced by a symlink.
    [ ! -e "$TARGET/.protocol" ] || [ -L "$TARGET/.protocol" ] || die '.protocol 是實體目錄，沒有覆寫'
    VERSION_DIR="$(cd "$VERSION_DIR" && pwd -P)" || die '無法解析版本目錄'
    MOUNT_TMP="$(mktemp -d "$TARGET/.protocol.XXXXXXXX")" || die '無法建立暫存目錄'
    if ! { ln -s "$VERSION_DIR" "$MOUNT_TMP/link" && mv -Tf "$MOUNT_TMP/link" "$TARGET/.protocol"; }; then
        rm -f "$MOUNT_TMP/link"
        rmdir "$MOUNT_TMP"
        die '無法原子替換 .protocol'
    fi
    rmdir "$MOUNT_TMP"
    python3 "$CORE_TOOL" lock-write "$TARGET" "$UPSTREAM_SHA" "$HERE" "${PROTOCOL_INSTALL_TRIGGER:-install.sh}" || die '無法寫入版本鎖'
    if [ -f "$TARGET/tools/.protocol-version" ]; then
        rm "$TARGET/tools/.protocol-version" || die '無法移除舊版本鎖'
        rmdir "$TARGET/tools" 2>/dev/null || :
    fi
fi

# ---- skill 連結（issues/323）-------------------------------------------------
# skill 本體隨 docs/agents/ 投放；各 agent 的 skill 目錄由 link_skills.sh 建相對 symlink。
# exit 3＝有衝突被略過（消費者自己決定），繼續；其他非 0 才中止。
if [ "$DRY_RUN" -eq 0 ] && [ -x "$HERE/tools/link_skills.sh" ]; then
    LINK_OUT="$("$HERE/tools/link_skills.sh" "$TARGET" 2>&1)"; LINK_RC=$?
    [ -z "$LINK_OUT" ] || printf '%s\n' "$LINK_OUT"
    if [ "$LINK_RC" -ne 0 ] && [ "$LINK_RC" -ne 3 ]; then
        die ".protocol/tools/link_skills.sh 失敗（exit $LINK_RC）"
    fi
fi

# ---- 目標端有、上游沒有的：列出來，不要動它 ----------------------------------
# 未知來源的舊檔仍只列不刪，避免過期檔案靜默留存。
# **「上游沒有」不是只問 $HERE 存不存在這個路徑**：docs/agents/legacy/ 這種被
# EXCLUDES 排除的子路徑，$HERE 底下仍然真實存在（issues/109 明講不刪這棵樹，
# 只是不投放）。只看存在與否會讓「先前裝過、現在已經不投放」的檔案永遠不出現
# 在這份清單裡，於是一個已經吃過舊版 legacy/ 的消費者，這份過期偵測對它視而
# 不見——那正是「已經沒有在投放了」該被回報卻沒被回報的那種靜默（issues/109 review）。
is_excluded_path() {
    local rel="$1" x
    for x in "${EXCLUDES[@]}"; do
        case "$rel" in
            "$x"*) return 0 ;;
        esac
    done
    return 1
}
for e in "${ENTRIES[@]}"; do
    case "$e" in
        */) while IFS= read -r f; do
                rel="${f#$TARGET/}"
                if ! [ -e "$HERE/$rel" ] || is_excluded_path "$rel"; then
                    printf '目標端有、上游沒有：%s\n' "$rel"
                fi
            done < <(find "$TARGET/$e" -type f 2>/dev/null)
            ;;
    esac
done

# Agent definitions remain relative links, just like skills.
if [ "$DRY_RUN" -eq 0 ]; then
    for definition in "$VERSION_DIR"/.claude/agents/*.md; do
        [ -f "$definition" ] || continue
        name="$(basename "$definition")"
        link="$TARGET/.claude/agents/$name"
        wanted="../../.protocol/.claude/agents/$name"
        if [ -L "$link" ] && [ "$(readlink "$link")" = "$wanted" ]; then
            continue
        elif [ -e "$link" ] || [ -L "$link" ]; then
            printf '衝突：%s 已存在，沒有覆寫。\n' "$link"
        else
            mkdir -p "$(dirname "$link")" && ln -s "$wanted" "$link" || die '無法建立 agent 連結'
        fi
    done
fi

# Upstream-relative paths read through git at $UPSTREAM_SHA (issues/572), not mount paths.
SETTINGS_HOOKS_REL='docs/agents/settings-hooks.json'; SKELETON_REL='docs/agents/protocol-config.skeleton.json'  # mount-literal

# ---- 註冊 hook：**加進去，永遠不拿掉** ---------------------------------------
# `.claude/settings.json` 不在 MANIFEST 上，理由是投放整份會蓋掉消費者的權限設定，
# 而那個覆寫是靜默的。但「印一段請你自己貼」也不對——**沒貼就是閘門不存在，
# 而它看起來一切正常**。所以這裡做的是加法合併：協定要的 hook 條目不在就補上，
# 已經在的不動，消費者自己的任何條目一個都不碰。
merge_settings() {
    "$1" - "$TARGET" "$HERE" "$DRY_RUN" "$UPSTREAM_SHA" "$SETTINGS_HOOKS_REL" <<'PYEOF'
import json, pathlib, re, subprocess, sys

target, here, dry = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3] == '1'
# issues/572: the hook list of the commit being installed, read through git (not the working tree).
want = json.loads(subprocess.run(
    ['git', '-C', str(here), 'show', f'{sys.argv[4]}:{sys.argv[5]}'],
    capture_output=True, text=True, check=True).stdout)
path = target / '.claude/settings.json'

cur = {}
if path.exists():
    raw = path.read_text(encoding='utf-8')
    try:
        cur = json.loads(raw)
    except json.JSONDecodeError as exc:
        # 讀不懂就停手。**不要「修好」別人的設定檔**——把它換成一份我看得懂的，
        # 是這個 repo 記過的那種「用來復原的那一步才是破壞性的那一步」。
        print(f'目標端的 .claude/settings.json 不是合法 JSON（{exc}）。', file=sys.stderr)
        print('先修好它再跑一次。這支腳本不會覆寫一份它讀不懂的設定。', file=sys.stderr)
        sys.exit(3)

added = []
rewritten = []
hooks = cur.setdefault('hooks', {})
for event, entries in want.get('hooks', {}).items():
    have = hooks.setdefault(event, [])
    for entry in entries:
        # 判準是「這條指令已經註冊了嗎」，不是整個條目相等——消費者可能改過
        # timeout 或 matcher，而那是他的決定，不該被投放覆蓋回去。
        cmds = {h.get('command') for h in entry.get('hooks', [])}
        # 三代指令依工具名識別；只換指令，保留消費者的 matcher 與 timeout。
        def hook_tool(command):
            match = re.search(r'(?:bash (?:\.protocol/)?tools/(?:hooks/)?|\)/tools/(?:hooks/)?)([\w-]+\.sh)(?:[\'"]|$)', command)
            return match.group(1) if match else None

        wanted = {hook_tool(c): c for c in cmds if hook_tool(c)}
        for e in have:
            for h in e.get('hooks', []):
                c = h.get('command') or ''
                replacement = wanted.get(hook_tool(c))
                if replacement and c != replacement:
                    h['command'] = replacement
                    rewritten.append(f'{event}: {c} -> {h["command"]}')
        seen = {h.get('command') for e in have for h in e.get('hooks', [])}
        if cmds & seen:
            continue
        have.append(entry)
        added.append(f'{event}: ' + ', '.join(sorted(c for c in cmds if c)))

for line in rewritten:
    print(f'{"[dry-run] 會改寫" if dry else "改寫了"} hook  {line}')

import os
allowed = str((pathlib.Path(os.environ.get('XDG_DATA_HOME') or pathlib.Path.home() / '.local/share') / 'session-workflow').resolve())
additional = cur.setdefault('permissions', {}).setdefault('additionalDirectories', [])
permission_added = allowed not in additional
if permission_added:
    additional.append(allowed)
    print(f'{"[dry-run] 會加上" if dry else "加上了"} permissions.additionalDirectories：{allowed}')

if not added and not rewritten and not permission_added:
    print('hook 已經都註冊過了，settings.json 沒有動。')
    sys.exit(0)

for line in added:
    print(f'{"[dry-run] 會加上" if dry else "加上了"} hook  {line}')

if dry:
    sys.exit(0)

path.parent.mkdir(parents=True, exist_ok=True)
if path.exists():
    # 備份的檔名帶著「這是誰弄的」，而不是一個孤兒 .bak
    (path.parent / 'settings.json.before-protocol-install').write_text(
        path.read_text(encoding='utf-8'), encoding='utf-8')
path.write_text(json.dumps(cur, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
PYEOF
}

PYBIN=""
for cand in "$TARGET/.venv/bin/python" python3; do
    command -v "$cand" >/dev/null 2>&1 && { PYBIN="$cand"; break; }
done
[ -n "$PYBIN" ] || die '找不到 python3。hook 的合併需要它（協定的守衛本來就跑在裸的 python3 上）。'

printf '\n'
merge_settings "$PYBIN"
MERGE_RC=$?
[ "$MERGE_RC" -eq 0 ] || exit "$MERGE_RC"

# ---- 設定檔：不存在就給一份骨架 -------------------------------------------
# `94` 當時裁「找不到設定檔不是錯誤，是用預設值，不要印警告」，而那條在當時是對的:
# 預設值就是那個 repo 自己的值。**拆成獨立 repo 之後預設值換成了協定自己的，
# 所以一個沒有設定檔的消費者拿到的是別人的名字**——同一句話換了 repo 就從
# 「安靜是對的」變成「安靜是那個缺陷」。
# `issues/136`：骨架刻意不寫 `protected_paths` / `protected_paths_reason` /
# `document_exemptions` 這三個鍵——鍵不存在會退回 `tools/` 內建的預設值
# （fail-safe，見 `protocol_config.py` 的 `configured()`），寫成空值反而會關掉保護
# （fail-open）。骨架列出來的鍵都已經是安全的空預設，只有這三個是刻意留白。
if [ ! -e "$TARGET/.protocol.json" ] && [ "$DRY_RUN" -eq 0 ]; then
    # issues/572: the skeleton of the commit being installed, not the working tree's.
    git -C "$HERE" show "$UPSTREAM_SHA:$SKELETON_REL" > "$TARGET/.protocol.json" \
        || { rm -f "$TARGET/.protocol.json"; die "讀不到 $UPSTREAM_SHA 的 $SKELETON_REL"; }
    printf '\n寫了一份 .protocol.json 骨架。它刻意沒寫 protected_paths / protected_paths_reason /\n'
    printf 'document_exemptions 這三個鍵——鍵不存在時工具會退回內建預設（fail-safe）。\n'
    printf '這個 repo 需要保護哪些檔案，就自己填上這三個鍵。鍵表與可以抄的範例：\n'
    printf '.protocol/docs/agents/protocol-config.md\n'
elif [ -e "$TARGET/.protocol.json" ]; then
    printf '\n.protocol.json 已經在了，沒有動它。**設定是你的，不是上游的。**\n'
fi


# ---- QUEUE 骨架：只建立不存在的檔案（issues/364）---------------------------
for queue_file in QUEUE.md QUEUE-archive.md; do
    [ ! -e "$TARGET/.scratch/$queue_file" ] || continue
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '[dry-run] 會建立：.scratch/%s\n' "$queue_file"
        continue
    fi
    mkdir -p "$TARGET/.scratch" || die '無法建立 .scratch'
    if [ "$queue_file" = 'QUEUE.md' ]; then
        cat > "$TARGET/.scratch/$queue_file" <<'EOF'
# 未結的票

未結的票：`./.protocol/tools/board.py`（從票 header 現算）。
EOF
    else
        cat > "$TARGET/.scratch/$queue_file" <<'EOF'
# 已結案的票

由 `.protocol/tools/close_ticket.sh` 維護，不要手動編輯這張表。

| 票 | 結案日 | commit | 一句話（該票自己的標題） |
|---|---|---|---|
EOF
    fi
    [ $? -eq 0 ] || die "無法建立 .scratch/$queue_file"
    printf '已建立：.scratch/%s\n' "$queue_file"
done


# ---- 消費者的 CLAUDE.md：**問它，不要改它** ---------------------------------
# 投放把工具放進樹裡，而在 Claude Code 底下**只有消費者自己的 CLAUDE.md 會自動載入**
# ——`docs/agents/` 的每一份都是要有人點才會被讀到的連結。所以工具到了、沒有任何東西
# 提到它們，而那個失敗是靜默的：2026-08-18 上游量到兩棒 PUSH 在 mutate.sh 交付七小時後
# 仍然手打那套儀式，成因是它們不知道那支工具存在。
#
# 把這件事只寫進 install.md 是不夠的——**沒有人會自動讀 install.md**，那正是上面
# hook 合併那段註解否決過的「印一段請你自己貼」的同一個形狀。所以在這裡問，
# 趁還有人（或還有一個 session）在看著。
#
# **它不會去改 CLAUDE.md。** 合併散文與合併一份 JSON hook 清單不是同一個問題，
# 而一支會改寫別人規則書的工具，是這個 repo 在其他每一條路徑上都拒絕的東西。
RENAMED_DOCS=()
while IFS=' ' read -r old_doc new_doc; do
    if grep -Fq "$old_doc" "$TARGET/CLAUDE.md" 2>/dev/null; then
        RENAMED_DOCS+=("$old_doc → $new_doc")
    fi
done <<'EOF'
docs/agents/TOOLS.md docs/agents/tools.md
docs/agents/INSTALL.md docs/agents/install.md
docs/agents/INTEGRATION.md docs/agents/integration.md
docs/agents/ARCHITECTURE.md docs/agents/architecture.md
EOF
if [ "${#RENAMED_DOCS[@]}" -gt 0 ]; then
    printf '\n目標端的 CLAUDE.md 含舊文件路徑，請依改名對照更新：\n'
    printf '  %s\n' "${RENAMED_DOCS[@]}"
    printf '無法證明與舊版本相同的舊檔會留在目標端，列在上面的「目標端有、上游沒有」清單。\n'
    printf '這支工具不改寫目標端的 CLAUDE.md。\n'
elif ! grep -Fq 'docs/agents/tools.md' "$TARGET/CLAUDE.md" 2>/dev/null; then  # mount-literal: 新舊寫法都算貼過
    cat <<EOF

**目標端的 CLAUDE.md 沒有提到這套協定**（找不到那個檔案也算這一種）。
只有 CLAUDE.md 會自動載入，所以在補上之前，投放進去的工具對每一個 session
都等於不存在——它們會手打這些工具已經包起來的流程，而那看起來一切正常。

請把下面這段貼進 $TARGET/CLAUDE.md（位置隨意）：

  ## 這個 repo 用的跨 session 協定

  工具索引在 \`.protocol/docs/agents/tools.md\`——**要動手之前先看那一份，**
  **不要自己手打它已經包起來的流程。** 票的規格在 \`.protocol/docs/agents/issue-tracker.md\`。

  - **反向突變用 \`./.protocol/tools/mutate.sh\`**，不要手打，也不要用 \`git checkout --\` 還原。
  - **整合 worktree 用 \`./.protocol/tools/integrate.sh --post-merge <worktree> -- <覆蓋測試>\`**，
    規則在 \`.protocol/docs/agents/integration.md\`；全套測試由背景的 \`./.protocol/tools/trunk_verify.sh --watch\` 跑。
  - **關票只有一種寫法**：\`./.protocol/tools/close_ticket.sh <票檔>\`。
  - **手開第二個常駐 session 要給它 \`SESSION_ROLE=implementer\`**，
    否則角色解析的預設值會讓它也變成裁決端，而沒有任何東西會說。

（貼好之後再跑一次投放，這段就不會再出現。）
EOF
fi


# ---- 消費者 CLAUDE.md 裡的舊整合順序：**一樣是問它，不改它**（issues/226）----
# 整合規則從 2026-10-17 起跟著工具投放（`docs/agents/integration.md`），PUSH 提示詞
# 與閘門指向的是那一份。消費者 CLAUDE.md 若還留著上游舊版的「先併入、再驗證、最後
# `--ff-only`」，那段散文會跟投放進去的提示詞互相矛盾——而這支工具不改它，所以說出來。
if grep -q '先併入、再驗證' "$TARGET/CLAUDE.md" 2>/dev/null; then
    cat <<EOF

**目標端的 CLAUDE.md 還留著舊的整合順序**（「先併入、再驗證、最後 \`--ff-only\`」那一節）。
整合規則現在跟著工具投放：\`.protocol/docs/agents/integration.md\`（合併後驗證：\`integrate.sh --post-merge\`
+ 背景的 \`trunk_verify.sh --watch\`），PUSH 提示詞指向的也是那一份。
舊那一節會跟它互相矛盾——請把它換成一行指向 \`.protocol/docs/agents/integration.md\` 的說明。
（這支工具不改 CLAUDE.md；改好之後再跑一次投放，這段就不會再出現。）
EOF
fi

# ---- 使用者層級的那一行：**問它，不要寫它** ---------------------------------
# 一個什麼都還沒裝的 repo，它的 session 沒有任何方式知道協定在哪
# ——`tools/.protocol-version` 是投放**之後**才存在的。唯一能接住那個時刻的
# 是使用者層級的 `~/.claude/CLAUDE.md`（每個 repo 都會載入）。
#
# **不寫它，理由與不寫消費者的 CLAUDE.md 相同、而且更強**：它會套到這台機器上
# 每一個 repo。`CLAUDE.md` 對「一個設定悄悄套到所有 session」已經記過一次代價。
#
# 印在這裡的時機是「事後」——你能跑投放，就表示你已經找到協定了。
# **它幫的是下一個 repo**，而那正是這一行存在的理由。
GLOBAL_RULEBOOK="${HOME:-}/.claude/CLAUDE.md"
if ! grep -q '跨 session 工作流協定' "$GLOBAL_RULEBOOK" 2>/dev/null; then
    cat <<EOF

**這台機器的 $GLOBAL_RULEBOOK 沒有指向這套協定。**
下一個還沒裝過的 repo，它的 session 會沒有任何方式知道協定在哪
（記著上游路徑的 .git/session-workflow/version 是投放之後才有的）。
貼一次就好，之後每個 repo 都吃得到：

  ## 跨 session 工作流協定（所有 repo 共用）

  協定 repo：\`$HERE\`

  - **這個 repo 還沒裝過** → cd 到協定 repo，跑 \`./install.sh <這個 repo 的絕對路徑>\`
    （先 --dry-run 看會改什麼）。安裝與更新是同一條指令。
  - **已經裝過、想知道是不是舊的** → 在本 repo 跑 \`./.protocol/tools/needs_reinstall.sh\`。
  - 裝完之後怎麼用：\`.protocol/docs/agents/tools.md\`（工具索引）。

（投放不會替你寫這個檔案：它會套到你每一個 repo。）
EOF
fi

# ---- 初次導入：唯讀檢查，不代跑補救指令 ------------------------------------
printf '\n初次導入檢查清單：\n'
if git -C "$TARGET" rev-parse --verify HEAD^{commit} >/dev/null 2>&1; then
    printf '  ✓ commit：目標端已有 commit\n'
else
    printf '  ✗ commit：git -C %q add -A && git -C %q commit -m init\n' "$TARGET" "$TARGET"
fi
if git -C "$TARGET" show-ref --verify --quiet refs/heads/master; then
    printf '  ✓ master\n'
else
    printf '  ✗ master：git -C %q branch -m master\n' "$TARGET"
fi
if git -C "$TARGET" show-ref --verify --quiet refs/heads/verified; then
    printf '  ✓ verified\n'
else
    printf '  ✗ verified：./.protocol/tools/trunk_verify.sh --once（綠了才建立），接著 ./.protocol/tools/services.sh start\n'
fi
if { [ -f "$TARGET/.ignore" ] && grep -Eq '^[[:space:]]*/?\.scratch/?[[:space:]]*$' "$TARGET/.ignore"; } ||
   { [ -f "$TARGET/.rgignore" ] && grep -Eq '^[[:space:]]*/?\.scratch/?[[:space:]]*$' "$TARGET/.rgignore"; }; then
    printf '  ✓ .ignore（已排除 .scratch/）\n'
else
    printf '  ✗ .ignore：建議於目標根目錄建立 .ignore 加入 .scratch/，避免 rg／agent 搜尋程式碼時灌入歷史票雜訊\n'
fi
BOOTSTRAP_CONFIG="$TARGET/.protocol/tools/lib/protocol_config.py"
[ "$DRY_RUN" -eq 1 ] && BOOTSTRAP_CONFIG="$HERE/tools/lib/protocol_config.py"
if [ -f "$BOOTSTRAP_CONFIG" ] && BOOTSTRAP_LINKS="$(PROTOCOL_REPO_ROOT="$TARGET" python3 "$BOOTSTRAP_CONFIG" get worktree_links 2>/dev/null)"; then
    if [ -z "$BOOTSTRAP_LINKS" ]; then
        BOOTSTRAP_LINKS=$'.venv\tmake verify 第一步就會死在 `.venv/bin/python: not found`（Makefile 用相對路徑）\nfrontend/node_modules\t前端那一半跑不起來，於是 make verify 只有後端有效'
    fi
    while IFS=$'\t' read -r bootstrap_path bootstrap_consequence; do
        [ -n "$bootstrap_path" ] || continue
        if [ -e "$TARGET/$bootstrap_path" ]; then
            printf '  ✓ %s\n' "$bootstrap_path"
        else
            printf '  ✗ %s：請在目標主樹備好此路徑 —— %s\n' "$bootstrap_path" "$bootstrap_consequence"
        fi
    done <<< "$BOOTSTRAP_LINKS"
else
    printf '  · 目標端設定讀不到，略過 worktree_links 檢查。\n'
fi

printf '\n然後在目標端跑一次，三個都要 exit 0：\n'
printf '   ./.protocol/tools/board.py && python3 .protocol/tools/check_queue.py && ./.protocol/tools/roster.py\n'
