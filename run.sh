#!/usr/bin/env bash

SESSION_NAME="manage"

# 刪除舊的同名 tmux session
tmux kill-session -t "$SESSION_NAME" 2>/dev/null || true

# 建立新的 tmux session
tmux new-session -d -s "$SESSION_NAME"

# 啟動 Conda 環境
tmux send-keys -t "$SESSION_NAME" \
  "conda activate flask" C-m

# 執行 app.py
tmux send-keys -t "$SESSION_NAME" \
  "python app.py" C-m

# 進入 tmux
tmux attach -t "$SESSION_NAME"
