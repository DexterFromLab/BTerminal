# Obraz sesji agenta BTerminala (R63 / ZAD-036).
#
# Jedna maszyna, wiele zakładek — każda zakładka w trybie „docker” dostaje
# własny kontener z tego obrazu. W środku żyje użytkownik `agent`, katalog
# projektu jest podmontowany pod /work, a dom agenta (logowanie claude,
# konfiguracja) przychodzi z hosta jako montowanie, więc obraz zostaje czysty.
#
# Budowanie:            docker/agent/build.sh
# Wariant z Javą:       docker/agent/build.sh --tools java
FROM ubuntu:24.04

# UID/GID użytkownika `agent` musi zgadzać się z użytkownikiem hosta —
# BTerminal uruchamia kontener z `--user <uid>:<gid>`, a montowany dom
# ma prawa hosta. Domyślnie 1000:1000, czyli pierwszy zwykły użytkownik.
ARG AGENT_UID=1000
ARG AGENT_GID=1000
# Warstwy opcjonalne: "java" dokłada JDK 21 i Mavena, "docker" klienta dockera.
ARG TOOLS=""
# Wersja Claude Code w obrazie. Pin, żeby dwa kontenery z tego samego tagu
# nie różniły się CLI; podbicie = świadoma zmiana obrazu.
ARG CLAUDE_CODE_VERSION=2.1.263

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    NPM_CONFIG_PREFIX=/usr/local \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git gnupg jq less locales openssh-client \
        python3.12 python3.12-venv python3-pip ripgrep tzdata unzip \
    && rm -rf /var/lib/apt/lists/*

# Node 22 + Claude Code CLI (to samo, co instaluje BTerminal natywnie).
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && rm -rf /var/lib/apt/lists/*

# Warstwy opcjonalne sterowane --build-arg TOOLS="java docker-cli".
RUN set -eu; \
    for tool in ${TOOLS}; do \
      case "$tool" in \
        java) apt-get update && apt-get install -y --no-install-recommends openjdk-21-jdk maven && rm -rf /var/lib/apt/lists/* ;; \
        docker-cli) apt-get update && apt-get install -y --no-install-recommends docker.io && rm -rf /var/lib/apt/lists/* ;; \
        *) echo "nieznane narzędzie w TOOLS: $tool" >&2; exit 1 ;; \
      esac; \
    done

# Narzędzia BTerminala dostępne w kontenerze tak samo jak na hoście.
COPY tools/ctx tools/tasks tools/consult tools/claude_log tools/btmsg tools/btfocus /usr/local/bin/
RUN chmod 0755 /usr/local/bin/ctx /usr/local/bin/tasks /usr/local/bin/consult \
        /usr/local/bin/claude_log /usr/local/bin/btmsg /usr/local/bin/btfocus

# Użytkownik agenta. Ubuntu 24.04 ma już `ubuntu` na 1000 — usuwamy go,
# żeby uid z hosta dało się przypisać naszemu użytkownikowi.
RUN if getent passwd "${AGENT_UID}" >/dev/null; then userdel -r "$(getent passwd "${AGENT_UID}" | cut -d: -f1)" 2>/dev/null || true; fi \
    && if ! getent group "${AGENT_GID}" >/dev/null; then groupadd -g "${AGENT_GID}" agent; fi \
    && useradd -m -u "${AGENT_UID}" -g "${AGENT_GID}" -s /bin/bash agent \
    && mkdir -p /work /etc/claude-code \
    && printf '{}\n' > /etc/claude-code/managed-settings.json \
    && chown -R "${AGENT_UID}:${AGENT_GID}" /work /home/agent

USER ${AGENT_UID}:${AGENT_GID}
WORKDIR /work
ENV HOME=/home/agent
CMD ["bash"]
