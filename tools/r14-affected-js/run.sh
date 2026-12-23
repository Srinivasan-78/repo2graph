# commit rep/$1, build, apply sed $3 to $2, run diff --affected-tests
cd $(dirname $0)/rep/$1 && rm -rf .git .r2g && git init -q . && echo .r2g > .gitignore && git add -A && git -c user.email=a@b -c user.name=a commit -qm i \
 && sed -i "$3" $2 && repo2graph build . >/dev/null 2>&1 && repo2graph diff --base-commit HEAD --affected-tests 2>&1 | grep -v '^$'; echo "[exit $?]"
