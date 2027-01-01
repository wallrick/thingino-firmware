#!/bin/sh
# shellcheck disable=SC1091,SC2018,SC2019,SC2268,SC3043

# Check authentication
. /var/www/x/auth.sh
require_auth

API_PATH="/x/tool-upgrade.cgi"
# sysupgrade reads files under this mount in place. Keep the session in RAM
# so a reboot invalidates any image left on removable storage.
UPLOAD_DIR=/tmp
# This board returned corrupt SD readbacks even for direct SCP transfers.
if grep -q '^IMAGE_ID=.*symynelec_window2k_t31l_sc231hai_atbm6062cu' /etc/os-release /rom/etc/os-release 2>/dev/null; then
	PAUSE_FOR_RAM=1
elif
	grep -q '^/dev/mmcblk0p1 /mnt/mmcblk0p1 [^ ]* rw,' /proc/mounts; then
	UPLOAD_DIR=/mnt/mmcblk0p1/.thingino-fw-web
fi
UPLOAD_TARGET="$UPLOAD_DIR/fw-web.bin"
UPLOAD_PART="$UPLOAD_DIR/fw-web.part"
UPLOAD_SESSION="/tmp/fw-web.session"
UPLOAD_VERIFIED="/tmp/fw-web.verified"
UPLOAD_CHUNK_MAX=131072
SYSUPGRADE_BIN="/sbin/sysupgrade"
OTA_ENABLED=false
OTA_PRE_COMMAND="touch /tmp/webupgrade;"

REQUEST_ACTION=""
REQUEST_PARTITION=""
REQUEST_UPLOAD_ID=""
REQUEST_OFFSET=""
REQUEST_TOTAL=""
REQUEST_SHA256=""
REQUEST_CHUNK_SHA=""
POST_action=""
POST_option=""
REQUEST_BODY=""

json_escape() {
	printf '%s' "$1" | sed \
		-e 's/\\/\\\\/g' \
		-e 's/"/\\"/g' \
		-e "s/\r/\\r/g" \
		-e "s/\n/\\n/g"
}

send_json() {
	local payload="$1"
	local status="${2:-200 OK}"
	printf 'Status: %s\n' "$status"
	cat <<EOF
Content-Type: application/json
Cache-Control: no-store
Pragma: no-cache
Connection: close

$payload
EOF
	exit 0
}

json_error() {
	local code="${1:-400}"
	local message="$2"
	local status="${3:-400 Bad Request}"
	send_json "{\"error\":{\"code\":$code,\"message\":\"$(json_escape "$message")\"}}" "$status"
}

bool_to_json() {
	[ "$1" = "true" ] && printf 'true' || printf 'false'
}

urldecode() {
	printf '%b' "$(echo "$1" | sed 's/+/ /g; s/%\([0-9A-Fa-f][0-9A-Fa-f]\)/\\x\1/g')"
}

parse_query_string() {
	local data="$1" pair key value
	[ -n "$data" ] || return
	local oldifs="$IFS"
	IFS='&'
	for pair in $data; do
		IFS="$oldifs"
		case "$pair" in
			*=*)
				key="${pair%%=*}"
				value="${pair#*=}"
				;;
			*)
				key="$pair"
				value=""
				;;
		esac
		key=$(urldecode "$key")
		value=$(urldecode "$value")
		case "$key" in
			pause_video) REQUEST_PAUSE="$value" ;;
			action) REQUEST_ACTION="$value" ;;
			partition) REQUEST_PARTITION="$value" ;;
			upload_id) REQUEST_UPLOAD_ID="$value" ;;
			offset) REQUEST_OFFSET="$value" ;;
			total) REQUEST_TOTAL="$value" ;;
			chunk_sha) REQUEST_CHUNK_SHA="$value" ;;
			sha256) REQUEST_SHA256="$value" ;;
			*) : ;;
		esac
		IFS='&'
	done
	IFS="$oldifs"
}

read_request_body() {
	REQUEST_BODY=""
	local length="${CONTENT_LENGTH:-0}"
	case "$length" in
		'' | *[!0-9]*) length=0 ;;
	esac
	if [ "$length" -gt 0 ] 2>/dev/null; then
		REQUEST_BODY=$(dd bs=1 count="$length" 2>/dev/null)
	fi
}

parse_form_data() {
	local data="$1" pair key value
	POST_action=""
	POST_option=""
	[ -n "$data" ] || return
	local oldifs="$IFS"
	IFS='&'
	for pair in $data; do
		IFS="$oldifs"
		case "$pair" in
			*=*)
				key="${pair%%=*}"
				value="${pair#*=}"
				;;
			*)
				key="$pair"
				value=""
				;;
		esac
		key=$(urldecode "$key")
		value=$(urldecode "$value")
		case "$key" in
			action) POST_action="$value" ;;
			option) POST_option="$value" ;;
			*) : ;;
		esac
		IFS='&'
	done
	IFS="$oldifs"
}

list_mtd_partitions() {
	awk -F: '/^mtd[0-9]+/ { gsub(/ /, "", $1); print $1 }' /proc/mtd 2>/dev/null
}

partitions_json() {
	local data="$1"
	local first=1
	printf '['
	for part in $data; do
		[ -n "$part" ] || continue
		if [ $first -eq 0 ]; then printf ','; fi
		printf '{"id":"%s","label":"%s","download_url":"%s"}' \
			"$(json_escape "$part")" \
			"$(json_escape "$part")" \
			"$(json_escape "$API_PATH?partition=$part")"
		first=0
	done
	printf ']'
}

collect_command_output() {
	local label="$1"
	shift
	{
		printf '$ %s\n' "$label"
		"$@"
	} 2>&1 || true
}

file_size_bytes() {
	local file="$1"
	[ -f "$file" ] || return
	stat -c %s "$file" 2>/dev/null
}

build_state_payload() {
	local partitions partitions_json_str proc_mtd_table proc_mtd_table_b64
	local debug_proc_mtd debug_proc_mtd_b64 debug_df debug_df_b64 debug_upload debug_upload_b64 host stamp
	local backup_filename download_url upload_present upload_size
	partitions=$(list_mtd_partitions)
	partitions_json_str=$(partitions_json "$partitions")
	proc_mtd_table=$(cat /proc/mtd 2>/dev/null)
	proc_mtd_table_b64=$(printf '%s' "$proc_mtd_table" | base64 | tr -d '\n')
	debug_proc_mtd=$(collect_command_output 'cat /proc/mtd' cat /proc/mtd)
	debug_proc_mtd_b64=$(printf '%s' "$debug_proc_mtd" | base64 | tr -d '\n')
	debug_df=$(collect_command_output 'df -h' df -h)
	debug_df_b64=$(printf '%s' "$debug_df" | base64 | tr -d '\n')
	debug_upload=$(collect_command_output "ls -lh $UPLOAD_TARGET" ls -lh "$UPLOAD_TARGET")
	debug_upload_b64=$(printf '%s' "$debug_upload" | base64 | tr -d '\n')
	host=$(hostname 2>/dev/null)
	[ -n "$host" ] || host="camera"
	stamp=$(date +%Y%m%d 2>/dev/null)
	[ -n "$stamp" ] || stamp="00000000"
	backup_filename="backup-${host}-${stamp}.tar.gz"
	download_url="$API_PATH?action=generate_backup"
	upload_present="false"
	upload_size=0
	if [ -s "$UPLOAD_TARGET" ]; then
		upload_present="true"
		upload_size=$(file_size_bytes "$UPLOAD_TARGET")
		[ -n "$upload_size" ] || upload_size=0
	fi
	cat <<EOF
{
  "backup": {
    "download_url": "$(json_escape "$download_url")",
    "filename": "$(json_escape "$backup_filename")",
    "description": "Creates a tar.gz archive of /etc for safekeeping."
  },
  "mtd": {
    "partitions": $partitions_json_str,
    "download_base": "$(json_escape "$API_PATH?partition=")",
    "table_base64": "$(json_escape "$proc_mtd_table_b64")",
    "warning": "Dumping flash partitions is intended for recovery experts."
  },
  "ota": {
    "options": [
      {"id":"full","label":"Full image","flag":"-f","description":"Will erase everything and install a pristine new image. No customization will survive. You will have to reconfigure the system from scratch."},
      {"id":"partial","label":"Partial update","flag":"-p","description":"Will keep overlay partition with configuration and changed files. Most likely will end up in conflicts, so you might need to reset and reconfigure the system."},
      {"id":"bootloader","label":"Bootloader","flag":"-b","description":"Writes new bootloader only. Relatively safe operation when you know what you are doing. Intended for developers."}
    ],
    "pre_command": "$(json_escape "$OTA_PRE_COMMAND")",
    "command": "$(json_escape "$SYSUPGRADE_BIN")",
    "notes": "Uses sysupgrade to fetch the latest Thingino release from GitHub."
  },
  "upload": {
    "target": "$(json_escape "$UPLOAD_TARGET")",
    "pre_command": "$(json_escape "$OTA_PRE_COMMAND")",
    "format": "application/octet-stream",
    "has_image": $(bool_to_json "$upload_present"),
    "size_bytes": $upload_size
  },
  "messages": {
    "backup_warning": "The archive includes Wi-Fi credentials, SSH certificates, and accounts for various services. Store securely!",
    "ota_warning": "OTA upgrade will reboot the camera when it finishes.",
    "flash_warning": "Uploading an invalid image may render the device unresponsive!"
  },
  "debug": {
    "proc_mtd_base64": "$(json_escape "$debug_proc_mtd_b64")",
    "df_base64": "$(json_escape "$debug_df_b64")",
    "upload_base64": "$(json_escape "$debug_upload_b64")"
  }
}
EOF
}

send_state_response() {
	local message="$1"
	local command="$2"
	local data response
	data=$(build_state_payload)
	response="{\"ok\":true"
	if [ -n "$message" ]; then
		response="$response,\"message\":\"$(json_escape "$message")\""
	fi
	if [ -n "$command" ]; then
		response="$response,\"command\":\"$(json_escape "$command")\""
	fi
	response="$response,\"data\":$data}"
	send_json "$response"
}

handle_backup_download() {
	local host stamp
	host=$(hostname 2>/dev/null)
	[ -n "$host" ] || host="camera"
	stamp=$(date +%Y-%m-%d 2>/dev/null)
	printf 'Content-Type: application/octet-stream\r\n'
	printf 'Content-Disposition: attachment; filename=backup-%s-%s.tar.gz\r\n\r\n' "$host" "$stamp"
	tar -cf - /etc 2>/dev/null | gzip
	exit 0
}

handle_partition_download() {
	local part="$REQUEST_PARTITION"
	[ -n "$part" ] || json_error 400 "Partition parameter is required."
	if [ -e "/dev/$part" ]; then
		printf 'Content-Type: application/octet-stream\r\n'
		printf 'Content-Disposition: attachment; filename=%s.bin\r\n\r\n' "$part"
		cat "/dev/$part"
		exit 0
	fi
	printf 'Content-Type: text/plain\r\n\r\n'
	printf 'Error: Invalid or missing partition.'
	exit 1
}

ota_command_for_option() {
	local option="$1" flag=""
	case "$(printf '%s' "$option" | tr 'A-Z' 'a-z')" in
		bootloader) flag="-b" ;;
		full) flag="-f" ;;
		'' | partial) flag="-p" ;;
		*) return 1 ;;
	esac
	if [ -n "$flag" ]; then
		printf '%s%s %s' "$OTA_PRE_COMMAND" "$SYSUPGRADE_BIN" "$flag"
	else
		printf '%s%s' "$OTA_PRE_COMMAND" "$SYSUPGRADE_BIN"
	fi
}

handle_ota_command() {
	local cmd
	[ "$OTA_ENABLED" = true ] || json_error 403 "OTA updates are disabled for this firmware." "403 Forbidden"
	cmd=$(ota_command_for_option "$POST_option") || json_error 422 "Unsupported OTA option."
	send_state_response "" "$cmd"
}

lock_upload() {
	local path
	exec 9>/tmp/fw-web.lock
	flock -n 9 || json_error 409 "A firmware operation is already running." "409 Conflict"
	for path in "$UPLOAD_DIR" "$UPLOAD_PART" "$UPLOAD_TARGET"; do
		[ ! -L "$path" ] && { [ ! -e "$path" ] || [ "$path" = "$UPLOAD_DIR" ] || [ -f "$path" ]; } || json_error 409 "Invalid staging path." "409 Conflict"
	done
}

is_decimal() {
	case "$1" in
		'' | *[!0-9]*) return 1 ;;
		*) return 0 ;;
	esac
}

firmware_flash_size() {
	local partition
	partition=$(awk -F: '/"all"$/ {print $1}' /proc/mtd)
	if [ -n "$partition" ]; then
		cat "/sys/class/mtd/$partition/size"
	else
		awk -F: '/^mtd[0-9]+:/ && !/"upgrade"$/ {print $1}' /proc/mtd |
			while read -r partition; do cat "/sys/class/mtd/$partition/size"; done |
			awk '{sum += $1} END {print sum}'
	fi
}

upload_session_matches() {
	local saved_id saved_total saved_sha saved_dir
	[ -r "$UPLOAD_SESSION" ] || return 1
	read -r saved_id saved_total saved_sha saved_dir <"$UPLOAD_SESSION"
	[ "$saved_dir" = "$UPLOAD_DIR" ] &&
		[ "$saved_id" = "$REQUEST_UPLOAD_ID" ] &&
		[ "$saved_total" = "$REQUEST_TOTAL" ] &&
		[ "$saved_sha" = "$REQUEST_SHA256" ]
}

upload_response() {
	local received="$1" digest="${2:-}"
	[ ! -f /tmp/fw-web.pause ] || touch /tmp/fw-web.pause
	if [ -n "$digest" ]; then
		send_json "{\"ok\":true,\"received_bytes\":$received,\"sha256\":\"$digest\"}"
	else
		send_json "{\"ok\":true,\"received_bytes\":$received}"
	fi
}

# tmpfs capacity alone does not measure free RAM. Reserve 4 MiB for CGI,
# TLS and system services. Older kernels lack MemAvailable.
ram_available() {
	awk -v need=$((($1 + 1023) / 1024 + 4096)) '
		/^MemAvailable:/ { available=$2 }
		/^MemFree:|^Inactive\(file\):/ { estimate+=$2 }
		/^MemFree:|^Buffers:|^Cached:/ { cache+=$2 }
		/^Shmem:|^Mapped:|^Dirty:|^Writeback:/ { cache-=$2 }
		END {
			if (cache > estimate) estimate=cache
			exit ((available ? available : estimate) < need)
		}
	' /proc/meminfo
}

restore_video() {
	rm -f /tmp/fw-web.pause
	/etc/init.d/S31raptor start 8>&- 9>&- </dev/null >/dev/null 2>&1
	if [ -x /etc/init.d/S33raptor-privacy ]; then
		/etc/init.d/S33raptor-privacy start 8>&- 9>&- </dev/null >/dev/null 2>&1
	fi
}

start_video_timer() {
	[ ! -f /tmp/fw-web.pause ] || return
	touch /tmp/fw-web.pause || json_error 500 "Cannot schedule video recovery."
	(
		trap '' HUP
		while [ -f /tmp/fw-web.pause ]; do
			sleep 15
			flock -n 8 || continue
			if [ -f /tmp/fw-web.pause ] && [ ! -f /tmp/webupgrade ] &&
				[ "$(($(date +%s) - $(stat -c %Y /tmp/fw-web.pause)))" -ge 300 ]; then
				rm -f /tmp/fw-web.part /tmp/fw-web.bin "$UPLOAD_SESSION" "$UPLOAD_VERIFIED"
				restore_video
				exit
			fi
			flock -u 8
		done
	) 9>&- 8>/tmp/fw-web.lock </dev/null >/dev/null 2>&1 &
}

handle_upload_start() {
	local flash_size free_kb received saved_sha
	case "$REQUEST_UPLOAD_ID" in
		????????????????????????????????) ;;
		*) json_error 400 "Invalid upload ID." ;;
	esac
	case "$REQUEST_UPLOAD_ID" in
		*[!a-f0-9]*) json_error 400 "Invalid upload ID." ;;
	esac
	is_decimal "$REQUEST_TOTAL" || json_error 400 "Invalid firmware size."
	case "$REQUEST_SHA256" in
		????????????????????????????????????????????????????????????????) ;;
		*) json_error 400 "Invalid firmware checksum." ;;
	esac
	case "$REQUEST_SHA256" in
		*[!a-f0-9]*) json_error 400 "Invalid firmware checksum." ;;
	esac
	[ "${CONTENT_LENGTH:-0}" = 0 ] || json_error 400 "Upload start must not contain a body."
	flash_size=$(firmware_flash_size)
	[ "$REQUEST_TOTAL" -gt 0 ] && [ "$REQUEST_TOTAL" = "$flash_size" ] ||
		json_error 422 "Select a full firmware image matching the camera flash size." "422 Unprocessable Entity"

	umask 077
	lock_upload
	if upload_session_matches; then
		if [ -f "$UPLOAD_PART" ]; then
			received=$(file_size_bytes "$UPLOAD_PART")
		else
			received=0
			if [ -f "$UPLOAD_TARGET" ] && [ "$(file_size_bytes "$UPLOAD_TARGET")" = "$REQUEST_TOTAL" ]; then
				saved_sha=$(sha256sum "$UPLOAD_TARGET" | awk '{print $1}')
				[ "$saved_sha" = "$REQUEST_SHA256" ] && received="$REQUEST_TOTAL"
			fi
		fi
		upload_response "$received"
	fi

	rm -f "$UPLOAD_SESSION" "$UPLOAD_VERIFIED" /tmp/fw-web.part /tmp/fw-web.bin
	if [ "$UPLOAD_DIR" != /tmp ] && [ -f /tmp/fw-web.pause ]; then
		restore_video
	fi
	if [ "$UPLOAD_DIR" = /tmp ]; then
		if { [ "$PAUSE_FOR_RAM" = 1 ] && pidof rvd >/dev/null; } || ! ram_available "$REQUEST_TOTAL"; then
			[ -x /etc/init.d/S31raptor ] && pidof rvd >/dev/null ||
				json_error 507 "Insufficient RAM to stage firmware safely." "507 Insufficient Storage"
			[ "$REQUEST_PAUSE" = 1 ] || json_error 412 "Pause streaming and recording to free RAM for this upload? Video will resume after reboot or after five minutes of inactivity." "412 Precondition Failed"
			start_video_timer
			/etc/init.d/S31raptor stop >/dev/null 2>&1
			if ! ram_available "$REQUEST_TOTAL"; then
				restore_video
				json_error 507 "Insufficient RAM even with video paused. Upload aborted." "507 Insufficient Storage"
			fi
		fi
	else
		[ ! -L "$UPLOAD_DIR" ] && mkdir -p "$UPLOAD_DIR" ||
			json_error 507 "Cannot create SD card staging directory." "507 Insufficient Storage"
		cd "$UPLOAD_DIR" || json_error 507 "SD card unavailable." "507 Insufficient Storage"
		rm -f "$UPLOAD_PART" "$UPLOAD_TARGET"
	fi
	free_kb=$(df -k "$UPLOAD_DIR" | awk 'END {print $4}')
	[ "$free_kb" -ge $(((REQUEST_TOTAL + 1023) / 1024 + 1024)) ] ||
		json_error 507 "Insufficient temporary space for firmware." "507 Insufficient Storage"

	: >"$UPLOAD_PART" || json_error 500 "Cannot create upload staging file." "500 Internal Server Error"
	printf '%s %s %s %s\n' "$REQUEST_UPLOAD_ID" "$REQUEST_TOTAL" "$REQUEST_SHA256" "$UPLOAD_DIR" >"$UPLOAD_SESSION.tmp" ||
		json_error 500 "Cannot create upload session." "500 Internal Server Error"
	mv -f "$UPLOAD_SESSION.tmp" "$UPLOAD_SESSION" ||
		json_error 500 "Cannot save upload session." "500 Internal Server Error"
	upload_response 0
}

handle_upload_chunk() {
	local length="${CONTENT_LENGTH:-}" end received chunk_sha stored_sha tmpfile
	case "$REQUEST_UPLOAD_ID" in
		????????????????????????????????) ;;
		*) json_error 400 "Invalid upload ID." ;;
	esac
	case "$REQUEST_UPLOAD_ID" in *[!a-f0-9]*) json_error 400 "Invalid upload ID." ;; esac
	is_decimal "$REQUEST_OFFSET" && is_decimal "$REQUEST_TOTAL" || json_error 400 "Invalid upload range."
	case "$REQUEST_SHA256" in
		????????????????????????????????????????????????????????????????) ;;
		*) json_error 400 "Invalid firmware checksum." ;;
	esac
	case "$REQUEST_SHA256" in *[!a-f0-9]*) json_error 400 "Invalid firmware checksum." ;; esac
	is_decimal "$length" && [ "$length" -gt 0 ] && [ "$length" -le "$UPLOAD_CHUNK_MAX" ] ||
		json_error 413 "Invalid upload chunk size." "413 Payload Too Large"
	case "$REQUEST_CHUNK_SHA" in
		manual) ;; # HTTP without Web Crypto still requires the full image digest.
		*[!a-f0-9]*) json_error 400 "Invalid chunk checksum." ;;
		*) [ "${#REQUEST_CHUNK_SHA}" = 64 ] || json_error 400 "Reload the upgrade page for checked uploads." ;;
	esac
	lock_upload
	upload_session_matches || json_error 410 "Upload session expired or storage changed. Restart the upload." "410 Gone"
	[ "$REQUEST_OFFSET" -le "$REQUEST_TOTAL" ] || json_error 416 "Upload offset is outside the firmware image." "416 Range Not Satisfiable"
	end=$((REQUEST_OFFSET + length))
	[ "$end" -le "$REQUEST_TOTAL" ] || json_error 416 "Chunk exceeds firmware size." "416 Range Not Satisfiable"
	received=$(file_size_bytes "$UPLOAD_PART") || json_error 410 "Upload staging file lost. Restart the upload." "410 Gone"
	if [ "$UPLOAD_DIR" = /tmp ] && ! ram_available "$((REQUEST_TOTAL - received))"; then
		rm -f "$UPLOAD_SESSION" "$UPLOAD_PART"
		[ ! -f /tmp/fw-web.pause ] || restore_video
		json_error 507 "RAM became too low. Upload aborted." "507 Insufficient Storage"
	fi
	tmpfile=$(mktemp /tmp/fw-web-chunk.XXXXXX) || json_error 500 "Cannot create upload chunk." "500 Internal Server Error"
	trap 'rm -f "$tmpfile"' EXIT
	if ! dd bs=65536 iflag=fullblock,count_bytes count="$length" of="$tmpfile" 2>/dev/null ||
		[ "$(file_size_bytes "$tmpfile")" != "$length" ]; then
		json_error 408 "Incomplete chunk. The upload can safely retry this chunk." "408 Request Timeout"
	fi

	chunk_sha=$(sha256sum "$tmpfile") || json_error 500 "Cannot hash incoming chunk." "500 Internal Server Error"
	chunk_sha=${chunk_sha%% *}
	[ "$REQUEST_CHUNK_SHA" = manual ] || [ "$chunk_sha" = "$REQUEST_CHUNK_SHA" ] ||
		json_error 408 "Incoming chunk checksum mismatch at byte $REQUEST_OFFSET." "408 Request Timeout"

	# A lost response may replay the last chunk. Rewrite the same range,
	# including a partial write, without duplicating or skipping bytes.
	[ "$received" -ge "$REQUEST_OFFSET" ] && [ "$received" -le "$end" ] ||
		json_error 409 "Unexpected upload position. Restart the upload." "409 Conflict"
	dd if="$tmpfile" of="$UPLOAD_PART" bs=32768 oflag=seek_bytes seek="$REQUEST_OFFSET" conv=notrunc,fsync 2>/dev/null ||
		json_error 507 "Cannot write firmware chunk." "507 Insufficient Storage"
	[ "$(file_size_bytes "$UPLOAD_PART")" = "$end" ] ||
		json_error 500 "Incomplete firmware chunk write." "500 Internal Server Error"
	stored_sha=$(dd if="$UPLOAD_PART" bs=32768 iflag=skip_bytes,count_bytes skip="$REQUEST_OFFSET" count="$length" 2>/dev/null | sha256sum)
	stored_sha=${stored_sha%% *}
	[ "$stored_sha" = "$chunk_sha" ] ||
		json_error 408 "Storage readback mismatch at byte $REQUEST_OFFSET." "408 Request Timeout"
	upload_response "$end" "$stored_sha"
}

handle_upload_finish() {
	local received digest expected_header
	case "$REQUEST_UPLOAD_ID" in
		????????????????????????????????) ;;
		*) json_error 400 "Invalid upload ID." ;;
	esac
	case "$REQUEST_UPLOAD_ID" in *[!a-f0-9]*) json_error 400 "Invalid upload ID." ;; esac
	case "$REQUEST_SHA256" in
		????????????????????????????????????????????????????????????????) ;;
		*) json_error 400 "Invalid firmware checksum." ;;
	esac
	case "$REQUEST_SHA256" in *[!a-f0-9]*) json_error 400 "Invalid firmware checksum." ;; esac
	[ "${CONTENT_LENGTH:-0}" = 0 ] || json_error 400 "Upload finish must not contain a body."
	lock_upload
	if upload_session_matches && [ ! -f "$UPLOAD_PART" ] && [ -f "$UPLOAD_TARGET" ]; then
		digest=$(sha256sum "$UPLOAD_TARGET" | awk '{print $1}')
		if [ "$digest" = "$REQUEST_SHA256" ]; then
			printf '%s %s\n' "$REQUEST_UPLOAD_ID" "$digest" >"$UPLOAD_VERIFIED.tmp" ||
				json_error 500 "Cannot save firmware verification state." "500 Internal Server Error"
			mv -f "$UPLOAD_VERIFIED.tmp" "$UPLOAD_VERIFIED" ||
				json_error 500 "Cannot save firmware verification state." "500 Internal Server Error"
			upload_response "$REQUEST_TOTAL" "$digest"
		fi
	fi
	upload_session_matches || json_error 410 "Upload session expired or storage changed. Restart the upload." "410 Gone"
	received=$(file_size_bytes "$UPLOAD_PART")
	[ "$received" = "$REQUEST_TOTAL" ] || json_error 409 "Firmware upload is incomplete at byte ${received:-0}." "409 Conflict"
	digest=$(sha256sum "$UPLOAD_PART" | awk '{print $1}') || json_error 500 "Cannot verify firmware checksum." "500 Internal Server Error"
	[ "$digest" = "$REQUEST_SHA256" ] || json_error 422 "Firmware checksum mismatch." "422 Unprocessable Entity"
	case "$(xxd -l 4 -p "$UPLOAD_PART")" in
		06050403) ;;
		*) expected_header=$(xxd -s 4 -l 4 -p "$UPLOAD_PART")
			[ "$expected_header" = "49504c5f" ] || json_error 422 "Unrecognized firmware header." "422 Unprocessable Entity" ;;
	esac
	mv -f "$UPLOAD_PART" "$UPLOAD_TARGET" || json_error 500 "Cannot stage verified firmware." "500 Internal Server Error"
	printf '%s %s\n' "$REQUEST_UPLOAD_ID" "$digest" >"$UPLOAD_VERIFIED.tmp" ||
		json_error 500 "Cannot save firmware verification state." "500 Internal Server Error"
	mv -f "$UPLOAD_VERIFIED.tmp" "$UPLOAD_VERIFIED" ||
		json_error 500 "Cannot save firmware verification state." "500 Internal Server Error"
	upload_response "$received" "$digest"
}

handle_manual_flash() {
	local digest requested_digest job status_file log_file state verified_id verified_sha
	[ "${CONTENT_LENGTH:-}" = 64 ] || json_error 400 "Missing firmware checksum."
	requested_digest=$(head -c 64)
	case "$requested_digest" in
		????????????????????????????????????????????????????????????????) ;;
		*) json_error 400 "Invalid firmware checksum." ;;
	esac
	case "$requested_digest" in *[!a-f0-9]*) json_error 400 "Invalid firmware checksum." ;; esac
	job="$REQUEST_UPLOAD_ID"
	case "$job" in
		????????????????????????????????) ;;
		*) json_error 400 "Missing or invalid upgrade job ID." ;;
	esac
	case "$job" in *[!a-f0-9]*) json_error 400 "Invalid upgrade job ID." ;; esac
	status_file="/tmp/fw-web-flash-$job.state"
	log_file="/tmp/fw-web-flash-$job.log"
	if [ -r "$status_file" ]; then
		state=$(cat "$status_file")
		case "$state" in
			running | success) send_json "{\"ok\":true,\"job\":\"$job\",\"state\":\"$state\"}" ;;
		esac
	fi
	lock_upload
	if [ -r "$UPLOAD_SESSION" ]; then
		read -r saved_id saved_total saved_sha saved_dir <"$UPLOAD_SESSION"
		[ "$saved_id" = "$job" ] && [ "$saved_sha" = "$requested_digest" ] && [ "$saved_dir" = "$UPLOAD_DIR" ] || json_error 410 "Upload storage changed." "410 Gone"
		[ -r "$UPLOAD_VERIFIED" ] || json_error 409 "Verify the staged firmware before applying it." "409 Conflict"
		read -r verified_id verified_sha <"$UPLOAD_VERIFIED"
		[ "$verified_id" = "$REQUEST_UPLOAD_ID" ] && [ "$verified_sha" = "$requested_digest" ] ||
			json_error 409 "The verified image does not match this firmware operation." "409 Conflict"
	else
		json_error 410 "Upload expired. Start again." "410 Gone"
	fi
	[ ! -e /tmp/sysupgrade/fw.bin ] || json_error 409 "Another firmware image is pending in sysupgrade." "409 Conflict"
	digest=$(sha256sum "$UPLOAD_TARGET" 2>/dev/null) || json_error 409 "Upload the firmware again." "409 Conflict"
	[ "$requested_digest" = "${digest%% *}" ] || json_error 409 "The staged firmware changed. Upload it again." "409 Conflict"
	touch /tmp/webupgrade || json_error 500 "Cannot prepare Web UI upgrade." "500 Internal Server Error"
	rm -f "$log_file" "$UPLOAD_VERIFIED"
	printf 'running\n' >"$status_file" || json_error 500 "Cannot save upgrade state." "500 Internal Server Error"
	(
		trap '' HUP INT TERM
		trap 'rm -f /tmp/webupgrade' EXIT
		"$SYSUPGRADE_BIN" -x -B "$UPLOAD_TARGET" >"$log_file" 2>&1
		if grep -q "Flash completed successfully" "$log_file"; then
			printf 'success\n' >"$status_file"
		else
			printf 'failed\n' >"$status_file"
		fi
	) </dev/null >/dev/null 2>&1 &
	send_json "{\"ok\":true,\"job\":\"$job\",\"state\":\"running\"}"
	exit 0
}

handle_flash_progress() {
	local job="$REQUEST_UPLOAD_ID" offset="${REQUEST_OFFSET:-0}" state status_file log_file size next
	case "$job" in
		????????????????????????????????) ;;
		*) json_error 400 "Invalid upgrade job ID." ;;
	esac
	case "$job" in *[!a-f0-9]*) json_error 400 "Invalid upgrade job ID." ;; esac
	is_decimal "$offset" || json_error 400 "Invalid progress offset."
	status_file="/tmp/fw-web-flash-$job.state"
	log_file="/tmp/fw-web-flash-$job.log"
	[ -r "$status_file" ] || json_error 404 "Upgrade job was not found." "404 Not Found"
	state=$(cat "$status_file")
	case "$state" in running | success | failed) ;; *) state=running ;; esac
	size=0
	[ ! -f "$log_file" ] || size=$(file_size_bytes "$log_file")
	[ "$offset" -le "$size" ] || offset="$size"
	next="$size"
	printf 'Status: 200 OK\r\n'
	printf 'Content-Type: text/plain; charset=utf-8\r\n'
	printf 'Cache-Control: no-store\r\n'
	printf 'X-Flash-State: %s\r\n' "$state"
	printf 'X-Flash-Offset: %s\r\n' "$next"
	printf '\r\n'
	if [ "$size" -gt "$offset" ]; then
		dd if="$log_file" bs=1 skip="$offset" 2>/dev/null
	fi
	exit 0
}

parse_query_string "$QUERY_STRING"

case "${REQUEST_METHOD:-GET}" in
	GET | HEAD | '')
		if [ "x$REQUEST_METHOD" = "xHEAD" ]; then
			send_json '{"ok":true}'
		fi
		if [ "$OTA_ENABLED" != true ] && [ -z "$REQUEST_ACTION$REQUEST_PARTITION" ]; then
			send_json '{"ok":true,"data":{"upload":{"format":"application/octet-stream"}}}'
		fi
		if [ "${REQUEST_ACTION}" = "flash-progress" ]; then
			handle_flash_progress
		fi
		if [ "${REQUEST_ACTION}" = "generate_backup" ]; then
			handle_backup_download
		fi
		if [ -n "$REQUEST_PARTITION" ]; then
			handle_partition_download
		fi
		send_state_response ""
		;;
	POST)
		case "${CONTENT_TYPE:-}" in
			application/octet-stream)
				case "$REQUEST_ACTION" in
					upload-start) handle_upload_start ;;
					upload-chunk) handle_upload_chunk ;;
					upload-verify) handle_upload_finish ;;
					flash) handle_manual_flash ;;
					*) json_error 400 "Missing firmware action." ;;
				esac
				;;
			multipart/form-data*)
				json_error 415 "Refresh the upgrade page and select the firmware again." "415 Unsupported Media Type"
				;;
			application/x-www-form-urlencoded*)
				[ "${CONTENT_LENGTH:-0}" -le 1024 ] || json_error 413 "Request too large." "413 Payload Too Large"
				read_request_body
				parse_form_data "$REQUEST_BODY"
				case "$POST_action" in
					ota | ota-command)
						handle_ota_command
						;;
					'' | *)
						json_error 400 "Unsupported action '${POST_action}'."
						;;
				esac
				;;
			*) json_error 415 "Unsupported request type." "415 Unsupported Media Type" ;;
		esac
		;;
	*)
		json_error 405 "Method $REQUEST_METHOD is not allowed." "405 Method Not Allowed"
		;;
esac
