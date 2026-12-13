#!/usr/bin/env bash

# ************************************************************************************************************
# Copyright (c) 2022 Salesforce, Inc.
# All rights reserved.

# UniTAO was originally created in 2022 by Shai Herzog & Yi Huo as an 
# Universal No-Coding Heterogeneous Infrastructure Maintenance & Inventory system that is holistically driven by open/community-developed semantic models/schemas.

# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.

# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>

# This copyright notice and license applies to all files in this directory or sub-directories, except when stated otherwise explicitly.

# unitao_deploy.sh、unitao_vds.sh、unitao_update.sh、mongo_deploy.sh 共用的函数，由它们 source（调用方先定义 die）。
#
# ---- 部署目录里的来源说明 ----
# 部署脚本把模板复制到目标目录后，在目录的 README.md 里写一段「来源」（见 deploy_source_note）：
# 从哪个仓库的哪个脚本部署、哪个提交，以及以后怎么更新。目标目录脱离仓库后，从 README 就能找回维护它的地方。
# 段用 HTML 注释标记括起来，脚本每次运行都替换它，所以重装或 unitao_update.sh 后跟着刷新；标记外的内容不动。

# deploy_source_note <目录> <mongodb|dataservice|inventory>：写入 / 刷新 <目录>/README.md 的来源段，放在标题下面。
# 仓库地址取自脚本所在检出的 origin；不是 git 检出（如解压的 tarball）时用主仓库地址。
# source 时算好 common.sh 的目录：调用方可能中途 cd 到部署目录，$0 的相对路径会失效
UNITAO_COMMON_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

deploy_source_note() {
    local dir=$1 kind=$2 root repo commit script readme block
    root=$(cd "$UNITAO_COMMON_DIR/.." && pwd)   # 仓库里的 docker-compose/
    repo=$(git -C "$root" remote get-url origin 2>/dev/null || true)
    commit=$(git -C "$root" rev-parse --short HEAD 2>/dev/null || true)
    [ -n "$repo" ] || repo=https://github.com/TuringCompute/UniTAO
    if [ "$kind" = mongodb ]; then script=mongo_deploy.sh; else script=unitao_deploy.sh; fi
    readme=$dir/README.md
    block=$(mktemp)
    {
        # 空行放在标记里面：替换时连它一起删掉，重跑不会越积越多
        printf '%s\n\n' '<!-- unitao-deployed-from-begin -->'
        printf '## Where this directory comes from\n\n'
        printf 'deployed with `docker-compose/script/%s` from %s' "$script" "$repo"
        [ -z "$commit" ] || printf ' at commit `%s`' "$commit"
        printf '. the template of this directory is `docker-compose/template/%s/`; `docker-compose/README.md` covers deploying, updating and removing it.\n\n' "$kind"
        if [ "$kind" = mongodb ]; then
            printf 'to update or reinstall, get the repository (`git pull` in a checkout) and run `mongo_deploy.sh %s` again; it keeps the values in `.env`.\n' "$dir"
        else
            printf 'to update, get the repository (`git pull` in a checkout) and run `docker-compose/script/unitao_update.sh %s`; it replaces `docker-compose.yml`, adds new `.env` variables and uses the newest image.\n' "$dir"
            [ "$kind" != dataservice ] || printf '\nto add shared / mirrored vDS, run `docker-compose/script/unitao_vds.sh %s`.\n' "$dir"
        fi
        printf '\n%s\n' '<!-- unitao-deployed-from-end -->'
    } > "$block"
    [ -f "$readme" ] || printf '# %s\n' "$kind" > "$readme"
    # 去掉上次写的段，再放到标题下面（没有标题时放最前面）；标记外一个字符都不动
    sed '/^<!-- unitao-deployed-from-begin -->$/,/^<!-- unitao-deployed-from-end -->$/d' "$readme" > "$readme.tmp.$$"
    if head -n 1 "$readme.tmp.$$" | grep -q '^# '; then
        { head -n 1 "$readme.tmp.$$"; cat "$block"; tail -n +2 "$readme.tmp.$$"; } > "$readme"
    else
        { cat "$block"; cat "$readme.tmp.$$"; } > "$readme"
    fi
    rm -f "$readme.tmp.$$" "$block"
}

# compose_up [<服务>]：docker compose up -d，镜像拉不下来时用本地的。
# 模板是 pull_policy: always，registry 连不上或下载卡住时 up 会一直挂着；这里先自己拉，
# PULL_STALL_SEC 秒没有任何进展（输出里没有出现新的一行）或拉取失败就放弃，有本地镜像就用它启动，没有就退出。
PULL_STALL_SEC=90
pull_image() {
    local log pid size last=-1 idle=0 rc=0
    log=$(mktemp)
    docker compose --progress plain pull "$@" >"$log" 2>&1 &
    pid=$!
    while kill -0 "$pid" 2>/dev/null; do
        sleep 5
        # 下载卡住时 compose 仍会反复打印同一行进度（Downloading 12.58MB），所以按不同的行数判断有没有进展
        size=$(sort -u "$log" | wc -l)
        if [ "$size" = "$last" ]; then idle=$((idle + 5)); else idle=0; last=$size; fi
        if [ "$idle" -ge "$PULL_STALL_SEC" ]; then
            kill "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
            rm -f "$log"
            echo "no progress for ${PULL_STALL_SEC}s"
            return 1
        fi
    done
    wait "$pid" || rc=$?
    [ "$rc" = 0 ] || grep -v '^ *$' "$log" | tail -n 1
    rm -f "$log"
    return "$rc"
}
compose_up() {
    local img reason
    img=$(docker compose config --images "$@" | head -n 1)
    if ! reason=$(pull_image "$@"); then
        docker image inspect "$img" >/dev/null 2>&1 || die "cannot pull $img ($reason) and there is no local copy of it"
        echo "!! cannot pull $img ($reason): starting with the local copy" >&2
    fi
    docker compose --progress quiet up -d --pull never "$@"
}
