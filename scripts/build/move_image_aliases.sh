#!/usr/bin/env bash
# Points :latest and every minor version (:1.2) at the newest release that has an image.
# It looks at all releases, so it does not matter which one was built last.
#
# Usage: move_image_aliases.sh IMAGE
set -euo pipefail

image="${1:?usage: move_image_aliases.sh IMAGE}"

tags="$(git ls-remote --tags --refs origin)"
versions="$(sed -nE 's#.*refs/tags/(v|othex-mesh-)([0-9]+\.[0-9]+\.[0-9]+)$#\2#p' <<<"$tags" | sort -uV)"

latest=""
declare -A newest=()
for version in $versions; do
  if ! answer="$(docker buildx imagetools inspect "$image:$version" 2>&1)"; then
    # Releases from before there were images have none. Only this answer says so: a failed
    # sign-in can end with "404 page not found", too.
    if [[ "$answer" == *"$image:$version: not found" ]]; then
      continue
    fi
    echo "::error::Could not look up $image:$version: $answer" >&2
    exit 1
  fi
  newest["${version%.*}"]="$version"
  latest="$version"
done

if [ -z "$latest" ]; then
  echo "::error::No release of $image has an image" >&2
  exit 1
fi

for minor in "${!newest[@]}"; do
  docker buildx imagetools create --tag "$image:$minor" "$image:${newest[$minor]}"
done
docker buildx imagetools create --tag "$image:latest" "$image:$latest"
echo "latest is $latest"
