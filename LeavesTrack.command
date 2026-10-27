#!/bin/zsh
# Double-click in Finder to start LeavesTrack. Close this window to quit.
cd "$(dirname "$0")"
ENV_NAME=leavestrack

# A double-clicked .command does not load ~/.zshrc, so find conda ourselves.
CONDA_BASE=""
for c in "$CONDA_EXE" "$(command -v conda 2>/dev/null)" \
         "$HOME/miniforge3/bin/conda" "$HOME/miniconda3/bin/conda" "$HOME/anaconda3/bin/conda" \
         "$HOME/opt/anaconda3/bin/conda" "$HOME/opt/miniconda3/bin/conda" "$HOME/mambaforge/bin/conda" \
         "/opt/homebrew/Caskroom/miniforge/base/bin/conda" "/opt/homebrew/anaconda3/bin/conda" \
         "/opt/anaconda3/bin/conda" "/opt/miniconda3/bin/conda" "/usr/local/anaconda3/bin/conda"; do
  if [ -n "$c" ] && [ -x "$c" ]; then CONDA_BASE="$("$c" info --base 2>/dev/null)"; [ -n "$CONDA_BASE" ] && break; fi
done

PY=""
if [ -n "$CONDA_BASE" ]; then
  eval "$("$CONDA_BASE/bin/conda" shell.zsh hook 2>/dev/null)"
  conda activate "$ENV_NAME" 2>/dev/null && PY="$(command -v python)"
  [ -z "$PY" ] && [ -x "$CONDA_BASE/envs/$ENV_NAME/bin/python" ] && PY="$CONDA_BASE/envs/$ENV_NAME/bin/python"
fi
if [ -z "$PY" ]; then
  for d in "$HOME"/*conda*/envs/$ENV_NAME "$HOME"/opt/*conda*/envs/$ENV_NAME "$HOME"/miniforge3/envs/$ENV_NAME /opt/*conda*/envs/$ENV_NAME; do
    [ -x "$d/bin/python" ] && PY="$d/bin/python" && break
  done
fi
if [ -z "$PY" ]; then
  echo "Could not find the conda env '$ENV_NAME'. In Terminal run:  conda activate $ENV_NAME ; which python"
  echo "and send that path to the developer. Press any key to close."; read -k1; exit 1
fi

echo "Starting LeavesTrack with $PY"
"$PY" -m leavestrack "$@"
