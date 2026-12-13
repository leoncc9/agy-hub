FROM ubuntu:24.04

RUN apt-get update -qq && \
    apt-get install -y -qq curl ca-certificates python3 git && \
    rm -rf /var/lib/apt/lists/* && \
    useradd -m -s /bin/bash agyuser

USER agyuser
WORKDIR /home/agyuser

RUN curl -fsSL https://antigravity.google/cli/install.sh | bash
ENV PATH="/home/agyuser/.local/bin:${PATH}"

CMD ["sleep", "infinity"]
