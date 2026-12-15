#!/bin/sh
set -eu

artifact="${PCIDS_ARTIFACT_PATH:-${FIRMWARE_PATH:-}}"
install_dir="${INSTALL_DIR:-/opt/pcids-app}"

[ -n "$artifact" ] || { echo '[ERROR] PCIDS_ARTIFACT_PATH is empty.'; exit 2; }
[ -f "$artifact" ] || { echo "[ERROR] Package does not exist: $artifact"; exit 2; }
artifact_name="${PCIDS_ARTIFACT_NAME:-${artifact##*/}}"

echo "[INSTALL] OS=${PCIDS_OS_TYPE:-linux}"
echo "[INSTALL] package=$artifact"
echo "[INSTALL] directory=$install_dir"

run_privileged() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo -n -- "$@"
  else
    echo '[ERROR] Package installation requires root or sudo.'
    return 2
  fi
}

fail() {
  echo "[ERROR] $*" >&2
  exit 2
}

install_image() (
  expected_sha="${PCIDS_ARTIFACT_SHA256:-}"
  case "$expected_sha" in
    *[!0123456789abcdefABCDEF]*) fail 'A valid repository SHA-256 is required for .img.' ;;
  esac
  [ "${#expected_sha}" -eq 64 ] || fail 'A valid repository SHA-256 is required for .img.'
  export PATH="$PATH:/usr/sbin:/sbin"
  for tool in debugfs blkid sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || fail "$tool is missing on the target."
  done

  case "$artifact" in /*) ;; *) artifact="$PWD/$artifact" ;; esac
  actual_sha=$(sha256sum < "$artifact") || fail 'Cannot read image SHA-256.'
  expected_sha=$(printf '%s' "$expected_sha" | tr 'A-F' 'a-f')
  [ "${actual_sha%% *}" = "$expected_sha" ] || fail 'Image SHA-256 does not match the repository reference.'
  [ "$(blkid -p -s TYPE -o value -- "$artifact")" = ext4 ] || fail 'Only a raw ext4 filesystem image is supported.'
  [ -z "$(blkid -p -s PTTYPE -o value -- "$artifact")" ] || fail 'Partitioned images are not supported.'

  umask 077
  work=$(mktemp -d) || fail 'Cannot create image extraction directory.'
  trap 'rm -rf -- "$work"' EXIT
  trap 'exit 2' HUP INT TERM
  cd "$work"
  echo '[INSTALL] Extracting application.deb and its checksum on the target'
  # debugfs is read-only unless -w is supplied. Never mount or write the image.
  for file in application.deb application.sha256; do
    debugfs -R "dump /$file $file" "$artifact" || fail "Cannot extract /$file from a raw ext4 image."
    [ -f "$file" ] && [ -s "$file" ] || fail "Missing /$file in raw ext4 image."
  done
  inner_sha=$(LC_ALL=C awk '
    NR == 1 { sub(/^\357\273\277/, ""); sub(/\r$/, "") }
    NR == 1 && length($1) == 64 && $1 !~ /[^0-9a-fA-F]/ &&
      (NF == 1 || (NF == 2 && ($2 == "application.deb" || $2 == "*application.deb"))) {
      hash = tolower($1)
    }
    END { if (NR != 1 || hash == "") exit 1; print hash }
  ' application.sha256) || fail 'Invalid /application.sha256 manifest.'
  actual_sha=$(sha256sum < application.deb) || fail 'Cannot read application.deb SHA-256.'
  [ "${actual_sha%% *}" = "$inner_sha" ] || fail 'application.deb SHA-256 does not match the image manifest.'

  install_deb ./application.deb
)

install_deb() (
  deb="$1"
  for tool in dpkg dpkg-deb dpkg-query; do
    command -v "$tool" >/dev/null 2>&1 || fail "$tool is missing on the target."
  done
  package=$(dpkg-deb -f "$deb" Package) || fail 'Cannot read the Debian package name.'
  version=$(dpkg-deb -f "$deb" Version) || fail 'Cannot read the Debian package version.'
  package_arch=$(dpkg-deb -f "$deb" Architecture) || fail 'Cannot read the Debian package architecture.'
  [ -n "$package" ] && [ -n "$version" ] || fail 'The Debian package has no name or version.'
  case "$package_arch" in ''|*[!a-z0-9-]*) fail 'Invalid Debian package architecture.' ;; esac
  native_arch=$(dpkg --print-architecture) || fail 'Cannot read target Debian architecture.'
  installed_package="$package"
  if [ "$package_arch" != all ] && [ "$package_arch" != "$native_arch" ]; then
    foreign_arch=$(dpkg --print-foreign-architectures) || fail 'Cannot read enabled foreign Debian architectures.'
    printf '%s\n' "$foreign_arch" | awk -v arch="$package_arch" '$0 == arch { found = 1 } END { exit !found }' ||
      fail "Package architecture $package_arch is not enabled on target ($native_arch)."
    installed_package="$package:$package_arch"
  fi
  echo "[INSTALL] Installing $package $version on the target with dpkg -i"
  run_privileged dpkg -i "$deb" || fail 'dpkg failed to install the Debian package. Check the preceding output and use root or non-interactive sudo for SSH installation.'
  installed=$(dpkg-query -W -f='${Status}\t${Version}' -- "$installed_package") || fail 'Installed package not found.'
  [ "$installed" = "$(printf 'install ok installed\t%s' "$version")" ] || fail 'Installed package version or status does not match.'
  echo "[INSTALL] verified $package $version"
)

case "$artifact_name" in
  *.[iI][mM][gG])
    install_image
    ;;
  *.[dD][eE][bB])
    install_deb "$artifact"
    ;;
  *.[rR][pP][mM])
    command -v rpm >/dev/null 2>&1 || { echo '[ERROR] rpm is missing.'; exit 2; }
    run_privileged rpm -Uvh --replacepkgs "$artifact"
    ;;
  *.tar.gz|*.tgz)
    mkdir -p "$install_dir"
    tar -xzf "$artifact" -C "$install_dir"
    ;;
  *.tar)
    mkdir -p "$install_dir"
    tar -xf "$artifact" -C "$install_dir"
    ;;
  *.zip)
    mkdir -p "$install_dir"
    command -v unzip >/dev/null 2>&1 || { echo '[ERROR] unzip is missing.'; exit 2; }
    unzip -o "$artifact" -d "$install_dir"
    ;;
  *.sh)
    mkdir -p "$install_dir"
    chmod 700 "$artifact"
    INSTALL_DIR="$install_dir" sh "$artifact"
    ;;
  *)
    echo '[INSTALL] 文件推送成功，未执行安装'
    ;;
esac

echo '[INSTALL] completed'
