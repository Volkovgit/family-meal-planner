#!/usr/bin/env bash
# install-agent-skills.sh
# Устанавливает набор скиллов для Python + JS/TS разработки в вашего ИИ-агента.
# Требуется: Node.js / npm (для npx) и git.
set -euo pipefail

AGENT="${1:-claude-code}"   # можно передать: claude-code, cursor, codex, copilot и т.д.

echo "📦 Установка скиллов для агента: $AGENT"

# 1) Основной набор: Mindrally/skills (265+ скиллов, включая Python, React, TypeScript, Vite, Git и др.)
#    Устанавливаем выборочно, чтобы не заваливать агента лишним.
npx -y skills@latest add Mindrally/skills \
  --agent "$AGENT" \
  --skill "typescript" \
  --skill "react" \
  --skill "vite" \
  --skill "python-testing" \
  --skill "web-development" \
  --skill "security-best-practices" \
  --skill "git-release" \
  -y

# 2) Качественные сквозные скиллы из JPeetz/agent-skills
#    (API-дизайн, CI/CD, ревью, безопасность)
npx -y skills@latest add JPeetz/agent-skills \
  --agent "$AGENT" \
  --skill "api-design-first" \
  --skill "ci-cd-pipeline-generator" \
  --skill "security-and-hardening" \
  --skill "code-review" \
  -y

# 3) Специализированный Python-бэкенд скилл (из репозитория diegosouzapw/awesome-omni-skill)
npx -y skills@latest add diegosouzapw/awesome-omni-skill \
  --agent "$AGENT" \
  --skill "backend-python-developer" \
  -y

# 4) Проверка: выводим список установленных скиллов
echo ""
echo "✅ Готово. Проверьте установленные скиллы:"
npx -y skills@latest list --agent "$AGENT" || true

echo ""
echo "Если ваш агент не поддерживается автоматически, скиллы также можно скопировать вручную."