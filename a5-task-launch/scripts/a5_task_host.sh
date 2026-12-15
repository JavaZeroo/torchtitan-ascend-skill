#!/usr/bin/env bash
set -euo pipefail

action=$1
root=$2
job=$3
shift 3
scripts="$root/.agents/skills/a5-task-launch/scripts"
task="$root/artifacts/a5-tasks/$job"
test -r "$task/spec.json"
name="ljb-a5-$job"
label="ljb.a5.task=$job"

cards() {
    timeout 15 npu-smi info | awk -F'|' '
        /Process id|No running processes found/ { process_table=1 }
        NF >= 5 {
            id=$2; model=$3; health=$4
            gsub(/[[:space:]]/, "", id)
            gsub(/[[:space:]]/, "", model)
            gsub(/[[:space:]]/, "", health)
            if (id ~ /^[0-9]+$/ && model ~ /^Ascend950(DT|PR)$/ && health == "OK") healthy[id]=model
            if (id ~ /^[0-9]+$/ && model ~ /^[0-9]+$/) busy[id]=1
        }
        END {
            if (!process_table || length(healthy) == 0) exit 1
            for (id in healthy) if (!(id in busy)) print id, healthy[id]
        }' | sort -n
}

free_cards() {
    local reserved available id model
    reserved=$(docker ps --filter label=ljb.a5.cards --format '{{.Label "ljb.a5.cards"}}')
    available=$(cards)
    while read -r id model; do
        if [[ -n $id ]] && ! grep -Fxq "$id" <<< "${reserved//,/$'\n'}"; then
            printf '%s %s\n' "$id" "$model"
        fi
    done <<< "$available"
}

weekly_store="$root/artifacts/a5-tasks/weekly-cache/sysroots"

prepare_weekly() (
    local base=$1 key=$2 install_name stage scratch
    [[ $key =~ ^[0-9a-f]{64}$ ]]
    mkdir -p "$weekly_store"
    exec 8>"$weekly_store/$key.lock"
    flock 8
    [[ ! -e $task/cancel ]] || exit 130
    if [[ -f $weekly_store/$key/ready ]]; then
        printf 'Reusing Weekly sysroot %s\n' "$key"
        exit 0
    fi
    stage=$(mktemp -d "$weekly_store/.install.XXXXXXXX")
    scratch=$stage
    install_name="ljb-a5-weekly-$job-${stage##*.}"
    cleanup_weekly() {
        local result=$?
        trap - EXIT
        if docker container inspect "$install_name" >/dev/null 2>&1; then
            docker rm -f "$install_name" >/dev/null || true
        fi
        for path in "$scratch" "$stage"; do
            if [[ -d $path ]]; then
                python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$path" ||
                    printf 'Weekly scratch cleanup incomplete: %s\n' "$path" >&2
            fi
        done
        exit "$result"
    }
    trap cleanup_weekly EXIT
    trap 'exit 130' HUP INT TERM
    if [[ -w /data/ljb/build ]]; then scratch=$(mktemp -d /data/ljb/build/a5-weekly.XXXXXXXX); fi
    mkdir -p "$scratch/"{home,tmp} "$stage/payload/runtime"
    printf 'Preparing Weekly sysroot %s in shared storage\n' "$key"
    docker run --rm --name "$install_name" --platform linux/arm64 --network host --user 0:0 \
        -e HOME=/root -e TMPDIR=/tmp -w /root \
        -v "$scratch/home:/root" -v "$scratch/tmp:/tmp" \
        -v "$stage/payload/runtime:/opt/cann-weekly" \
        -v "$task/weekly-packages:/packages:ro" \
        -v "$scripts/a5_task_install_weekly.sh:/install-weekly.sh:ro" \
        --entrypoint /bin/bash "$base" /install-weekly.sh
    cp "$task/weekly-packages/SHA256SUMS" "$stage/payload/"
    printf '%s\n' "$base" > "$stage/payload/base-image"
    touch "$stage/payload/ready"
    mv -T "$stage/payload" "$weekly_store/$key"
)

# Existing controllers may have an older host list. Enforce the same drain at
# the reservation boundary, while keeping inspection and cleanup available.
host_disabled() {
    local address
    [[ -s $scripts/a5_task_disabled_hosts.txt ]] || return 1
    for address in $(hostname -I); do
        if grep -Fxq "$address" "$scripts/a5_task_disabled_hosts.txt"; then return 0; fi
    done
    return 1
}
case "$action" in
    probe|image|build|launch)
        if host_disabled; then
            [[ $action != probe ]] || exit 0
            echo 'A5 host temporarily disabled for scheduling' >&2
            exit 75
        fi
        ;;
esac

case "$action" in
    probe)
        test "$(uname -m)" = aarch64
        docker info --format '{{.ServerVersion}}' >/dev/null
        free_cards
        ;;
    image)
        ref=$1
        weekly_key=${2:-}
        if [[ -n $weekly_key && ! ( $weekly_key =~ ^[0-9a-f]{64}$ && -f $weekly_store/$weekly_key/ready ) ]]; then
            printf 'Locked Weekly sysroot unavailable: %s\n' "$weekly_key" >&2
            exit 1
        fi
        if [[ $ref == *@sha256:* ]] && ! docker image inspect "$ref" >/dev/null 2>&1; then
            docker pull --platform linux/arm64 "$ref" >&2
        fi
        docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$ref"
        ;;
    build)
        base=$1
        weekly_key=$2
        tag=${4:-}
        context=${5:-build}
        if [[ -n $weekly_key ]]; then
            prepare_weekly "$base" "$weekly_key" >&2
        fi
        [[ ! -e $task/cancel ]] || exit 130
        tag_args=()
        if [[ -n $tag ]]; then
            if docker image inspect --format '{{.Id}}' "$tag" 2>/dev/null; then exit 0; fi
            tag_args=(-t "$tag")
        fi
        docker build --platform linux/arm64 --network host --build-arg "BASE=$base" \
            "${tag_args[@]}" --iidfile "$task/image-id.${3}" -f "$scripts/a5_task.Dockerfile" "$task/$context" >&2
        docker image inspect --format '{{.Id}}' "$(cat "$task/image-id.${3}")"
        ;;
    launch)
        image=$1
        requested=$2
        port=$3
        attempt=$4
        model=$5
        weekly_key=${6:-}
        # One lock per Docker host for final availability checks and reservation.
        exec 9>/var/lock/ljb-a5-task-launch.lock
        flock -w 15 9 || exit 75
        if host_disabled; then exit 75; fi
        [[ ! -e $task/$attempt/abandon ]] || exit 75
        if [[ -n $(docker ps -aq --filter "label=$label") ]]; then exit 76; fi
        available=$(free_cards)
        IFS=, read -ra ids <<< "$requested"
        options=()
        if [[ -n $weekly_key ]]; then
            [[ $weekly_key =~ ^[0-9a-f]{64}$ && -f $weekly_store/$weekly_key/ready ]]
            options+=(-v "$weekly_store/$weekly_key/runtime:/opt/cann-weekly:ro")
        fi
        for id in "${ids[@]}"; do
            [[ $id =~ ^[0-9]+$ ]] || exit 2
            grep -Fxq "$id $model" <<< "$available" || exit 75
            options+=(--device "/dev/davinci$id")
        done
        if [[ $port != 0 ]]; then
            sockets=$(ss -ltnH "( sport = :$port )")
            [[ -z $sockets ]] || exit 75
            reserved=$(docker ps --filter "label=ljb.a5.port=$port" -q)
            [[ -z $reserved ]] || exit 75
        fi
        for device in /dev/davinci_manager /dev/devmm_svm /dev/hisi_hdc /dev/ummu /dev/uburma; do
            if [[ -c $device ]]; then options+=(--device "$device"); fi
        done
        for path in /mnt/weight /etc/ascend_install.info /usr/local/Ascend/driver /usr/local/dcmi; do
            if [[ -e $path ]]; then options+=(-v "$path:$path:ro"); fi
        done
        inside=/data/l00913161/projects/torchtitan-ascend-dev
        smi=$(readlink -f "$(command -v npu-smi)")
        docker run --detach --name "$name" --init --network host --privileged --shm-size 8g \
            --label "$label" --label "ljb.a5.cards=$requested" --label "ljb.a5.port=$port" \
            "${options[@]}" -v "$root:$inside:ro" -v "$task:$inside/artifacts/a5-tasks/$job" \
            -v "$smi:/usr/local/bin/npu-smi:ro" -w "$inside" \
            -e "ASCEND_RT_VISIBLE_DEVICES=$requested" -e "A5_MASTER_PORT=$port" \
            --entrypoint /bin/bash "$image" "$inside/.agents/skills/a5-task-launch/scripts/a5_task_entry.sh" "$job" "$attempt"
        ;;
    inspect)
        exec 9>/var/lock/ljb-a5-task-launch.lock
        flock -w 20 9
        match=$(docker ps -aq --filter "label=$label")
        if [[ -z $match ]]; then
            printf 'missing\n'
        else
            docker inspect --format '{{.State.Status}} {{.State.ExitCode}} {{.Image}}' "$name"
        fi
        ;;
    stop|remove)
        match=$(docker ps -aq --filter "label=$label")
        [[ -n $match ]] || exit 0
        if [[ $action == stop ]]; then
            docker stop -t 15 "$name" >/dev/null
        else
            docker rm "$name" >/dev/null
        fi
        ;;
    *) exit 2 ;;
esac
