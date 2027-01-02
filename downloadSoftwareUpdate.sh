#!/bin/bash

UPDATE_DEST="/TopStordata/"
LOGFILE="/var/log/update_script.log"

log() {
    echo "$(date +'%Y-%m-%d %H:%M:%S') - $1" | tee -a "$LOGFILE"
}

error_exit() {
    log "ERROR: $1"
    exit 1
}

download_http() {
    URL=$1
    DEST=$2
    log "Downloading update from $URL..."
    # test 3001 QX-419 (F-079): curl without -f saved an HTTP error page (404) as update.tar.gz and the run ended "completed
    # successfully"; an HTTP error is a failure, and a failed download leaves no file behind
    wget -O "$DEST/update.tar.gz" "$URL" || curl -f -o "$DEST/update.tar.gz" "$URL" || { rm -f "$DEST/update.tar.gz"; error_exit "Failed to download from HTTP."; }
}

download_nfs() {
    SERVER=$1
    LOCATION=$2
    VERSION=$3
    MOUNT_POINT="/mnt/nfs_update"

    log "Mounting NFS share from $SERVER..."
    mkdir -p $MOUNT_POINT
    mount -t nfs "$SERVER:/$LOCATION" "$MOUNT_POINT" || error_exit "Failed to mount NFS."

    log "Searching for update file with version $VERSION..."
    FILE=$(find "$MOUNT_POINT" -type f -name "*${VERSION}*" | head -n 1)
    [[ -z "$FILE" ]] && error_exit "No update file found for version $VERSION on NFS."

    log "Copying update file $FILE..."
    cp "$FILE" "$UPDATE_DEST" || error_exit "Failed to copy file from NFS."

    log "Unmounting NFS..."
    umount "$MOUNT_POINT"
    rm -rf "$MOUNT_POINT"
}

download_cifs() {
    SERVER=$1
    LOCATION=$2
    VERSION=$3
    USERNAME=$4
    PASSWORD=$5
    MOUNT_POINT="/mnt/cifs_update"

    # test 3000 QX-418 (F-078): an SMB path is //server/share (the ':' form is NFS and never mounted); user and password go
    # through a mode-600 credentials file, not on the mount command line
    log "Mounting CIFS share //$SERVER/$LOCATION..."
    mkdir -p "$MOUNT_POINT"
    CRED=$(mktemp /root/.cifscred.XXXXXX); chmod 600 "$CRED"
    printf 'username=%s\npassword=%s\n' "$USERNAME" "$PASSWORD" > "$CRED"
    if command -v mount.cifs >/dev/null 2>&1; then
        mount -t cifs "//$SERVER/$LOCATION" "$MOUNT_POINT" -o credentials="$CRED"
    else
        # no cifs-utils: the kernel's own cifs mount does not read a credentials file
        mount -t cifs "//$SERVER/$LOCATION" "$MOUNT_POINT" -o "username=$USERNAME,password=$PASSWORD"
    fi
    MRC=$?
    rm -f "$CRED"
    [ $MRC -eq 0 ] || error_exit "Failed to mount CIFS."

    log "Searching for update file with version $VERSION..."
    FILE=$(find "$MOUNT_POINT" -type f -name "*${VERSION}*" | head -n 1)
    [[ -z "$FILE" ]] && error_exit "No update file found for version $VERSION on CIFS."

    log "Copying update file $FILE..."
    cp "$FILE" "$UPDATE_DEST" || error_exit "Failed to copy file from CIFS."

    log "Unmounting CIFS..."
    umount "$MOUNT_POINT"
    rm -rf "$MOUNT_POINT"
}

download_local() {
    SOURCE=$1
    log "Copying update from local source $SOURCE..."
    cp -r "$SOURCE"/* "$UPDATE_DEST" || error_exit "Failed to copy from local path."
}

# Main script execution
if [[ "$1" == "--source-type" && -n "$2" && "$3" == "--source" && -n "$4" ]]; then
    TYPE=$2
    SOURCE=$4
    VERSION=$6
    LOCATION=$8
    # Initialize optional variables
    CIFS_USERNAME=""
    CIFS_PASSWORD=""

    # Parse optional CIFS credentials
    if [[ "$TYPE" == "cifs" ]]; then
        if [[ "$9" == "--username" && -n ${10} && "${11}" == "--password" && -n "${12}" ]]; then
            CIFS_USERNAME=${10}
            CIFS_PASSWORD=${12}
        else
            error_exit "CIFS requires --username and --password."
        fi
    fi

    if [[ "$TYPE" == "cifs" || "$TYPE" == "nfs" ]]; then
	if [[ "$7" == "--location" && -n "$8" ]]; then
	    LOCATION=$8
        else 
	    error_exit "$TYPE requires --location" 
	fi
    fi

    mkdir -p "$UPDATE_DEST"

    case $TYPE in
        http)
            download_http "$SOURCE" "$UPDATE_DEST"
            ;;
        nfs)
            download_nfs "$SOURCE" "$LOCATION" "$VERSION"
            ;;
        cifs)
            download_cifs "$SOURCE" "$LOCATION" "$VERSION" "$CIFS_USERNAME" "$CIFS_PASSWORD"
            ;;
        local)
            download_local "$SOURCE"
            ;;
        *)
            error_exit "Unsupported source type: $TYPE"
            ;;
    esac

    log "Update process completed successfully."
else
    echo "Usage: $0 --source-type <http|nfs|cifs|local> --source <path_or_url> --version <version> [--username <username> --password <password>]"
    exit 1
fi
