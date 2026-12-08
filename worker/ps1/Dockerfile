# Kit de PS1 do worker, numa build à parte (scripts/kit-ps1.sh): Ghidra com o JDK, mkpsxiso e PCSX-Redux. Sai como pasta
# (.cache/kit-ps1, fora do git) que o worker/Dockerfile copia pelo contexto "ps1". O nome da versão é o hash deste arquivo:
# o update só reconstrói o kit quando ele muda, e nunca por causa do cache do builder (que o buildx limpa sozinho) ou do
# segredo build_jobs (DW3, 05/11: o update do 71daa4b recompilou o PCSX-Redux com -j1 por 2 h).
#
# A imagem de build do PCSX-Redux (estágio ps1-emu). ARG de FROM fica antes do primeiro FROM. Fixa por digest: o :latest
# muda sozinho e invalida o cache do estágio, que recompila o emulador inteiro (mais de 1 h no operador, 2 vCPUs).
# Para trocar, pegue o índice novo (docker buildx imagetools inspect ghcr.io/pcsx-redux/pcsx-redux-build:latest).
ARG PCSX_REDUX_BUILD_IMAGE=ghcr.io/pcsx-redux/pcsx-redux-build:latest@sha256:6420eaf2bbce3aadd22dc273c5606278583fbc6f99d98f7c23a299bb1eb617af

# Kit de PS1 para o REA (worker/vvbuilder_worker/mcps.py): Ghidra com o carregador de PS-X EXE e de BIOS
# (ghidra_psx_ldr) e o dumpsxiso/mkpsxiso, que abrem a imagem de disco do PlayStation (BIN/CUE com setores XA).
# O REA aceita Ghidra 12.x (>= 12.1) com JDK 21 completo; o ghidra_psx_ldr compila até o 12.1.4.
FROM eclipse-temurin:21-jdk AS ps1-ghidra
ARG GHIDRA_VERSION=12.1.4
# O commit do ghidra_psx_ldr cujo CI compila contra o 12.1.4; o build dele usa o Gradle 8.14.4, como esse CI.
ARG PSX_LDR_REF=3050da64925b9aad299489468000dc62b835c09a
ARG GRADLE_VERSION=8.14.4
RUN apt-get update && apt-get install -y --no-install-recommends curl unzip jq git ca-certificates && rm -rf /var/lib/apt/lists/*
# O nome do zip leva a data do build do Ghidra: vem da própria release.
RUN url=$(curl -fsSL "https://api.github.com/repos/NationalSecurityAgency/ghidra/releases/tags/Ghidra_${GHIDRA_VERSION}_build" \
      | jq -r '.assets[] | select(.name | endswith(".zip")) | .browser_download_url' | head -n1) \
 && test -n "$url" && curl -fsSLo /tmp/ghidra.zip "$url" \
 && unzip -q /tmp/ghidra.zip -d /opt && mv /opt/ghidra_${GHIDRA_VERSION}_PUBLIC /opt/ghidra && rm /tmp/ghidra.zip
# Como no ps1-emu: o número de workers do Gradle vem do segredo build_jobs (vazio deixa o Gradle escolher).
RUN --mount=type=secret,id=build_jobs,env=BUILD_JOBS curl -fsSLo /tmp/gradle.zip "https://services.gradle.org/distributions/gradle-${GRADLE_VERSION}-bin.zip" \
 && unzip -q /tmp/gradle.zip -d /tmp && rm /tmp/gradle.zip \
 && git clone -q https://github.com/lab313ru/ghidra_psx_ldr.git /tmp/psx_ldr && cd /tmp/psx_ldr && git checkout -q ${PSX_LDR_REF} \
 && git submodule update -q --init --recursive \
 && GHIDRA_INSTALL_DIR=/opt/ghidra /tmp/gradle-${GRADLE_VERSION}/bin/gradle -q --no-daemon ${BUILD_JOBS:+--max-workers=$BUILD_JOBS} buildExtension \
 && unzip -q dist/*.zip -d /opt/ghidra/Ghidra/Extensions && rm -rf /tmp/psx_ldr /tmp/gradle-${GRADLE_VERSION} /root/.gradle
# A linguagem do PS1 compilada aqui: o .sla que vem no zip não é o formato do 12.1.4 ("Missing SLA format header"), e o
# Ghidra só a recompila sozinho numa pasta gravável, o que /opt/ghidra não é no oráculo nem no sandbox.
RUN langs=$(find /opt/ghidra/Ghidra/Extensions -path '*/data/languages' -type d) && test -n "$langs" \
 && for d in $langs; do /opt/ghidra/support/sleigh -a "$d"; done \
 && n=$(find $langs -name '*.slaspec' | wc -l) && test "$n" -gt 0 \
 && test "$(find $langs -name '*.sla' -newer /opt/ghidra/support/sleigh | wc -l)" -ge "$n" \
 && rm -rf /root/.config/ghidra /root/.cache/ghidra

FROM debian:bookworm AS ps1-iso
ARG MKPSXISO_VERSION=v2.30
RUN apt-get update && apt-get install -y --no-install-recommends git cmake build-essential ca-certificates && rm -rf /var/lib/apt/lists/*
RUN git clone -q --depth 1 --recurse-submodules --branch ${MKPSXISO_VERSION} https://github.com/Lameguy64/mkpsxiso.git /src \
 && cd /src && cmake --preset release && cmake --build --preset release && cmake --install ./build --prefix /opt/mkpsxiso

# Emulador de PS1 sem tela para o agente rodar o jogo da entrada: PCSX-Redux (GPL-2.0), com Lua para ler e escrever a
# RAM (PCSX.getMemPtr), capturar o frame (PCSX.GPU.takeScreenShot) e sair (PCSX.quit). Ele pede C++23, SDL3 e um
# glibc mais novo que o do bookworm: compila na imagem de build do próprio projeto (Ubuntu) e vem com as bibliotecas
# dele, o loader e o glibc incluídos, em /opt/pcsx-redux. Com -no-ui não abre janela, não precisa de X nem de GL.
FROM ${PCSX_REDUX_BUILD_IMAGE} AS ps1-emu
ARG PCSX_REDUX_REF=01a999f5af060c0bf38d3aeaba9fc706e355027c
# Compilações em paralelo (VVBUILDER_BUILD_JOBS no compose). Vazio usa todos os núcleos. Cada g++ do core pede ~1 GB:
# numa máquina pequena que também roda a pilha (o operador, 12 GB), use 1 (em 03/11/2026 o -j2 esgotou a memória).
# Chega como segredo do build, e não como ARG: segredo não entra na chave do cache, e trocar o número (ou rodar sem
# ele) não recompila o emulador inteiro (DW3, 03/11: 27 min no PC).
RUN --mount=type=secret,id=build_jobs,env=BUILD_JOBS git clone -q https://github.com/grumpycoders/pcsx-redux.git /src && cd /src && git checkout -q ${PCSX_REDUX_REF} \
 && git submodule update -q --init --recursive \
 && make -j"${BUILD_JOBS:-$(nproc)}" && strip pcsx-redux \
 && mkdir -p /opt/pcsx-redux/bin /opt/pcsx-redux/lib /opt/pcsx-redux/share/pcsx-redux/fonts /opt/pcsx-redux/share/pcsx-redux/i18n /opt/pcsx-redux/share/pcsx-redux/resources \
 && cp pcsx-redux /opt/pcsx-redux/bin/ && cp third_party/noto/* /opt/pcsx-redux/share/pcsx-redux/fonts/ \
 && cp i18n/*.po /opt/pcsx-redux/share/pcsx-redux/i18n/ && cp resources/*.lua resources/*.ico /opt/pcsx-redux/share/pcsx-redux/resources/ \
 && cp LICENSE /opt/pcsx-redux/LICENSE \
 && ldd pcsx-redux | awk '/=> \// {print $3} /^\t\/lib/ {print $1}' | sort -u | xargs -I{} cp -L {} /opt/pcsx-redux/lib/ \
 && patchelf --set-interpreter /opt/pcsx-redux/lib/ld-linux-x86-64.so.2 /opt/pcsx-redux/bin/pcsx-redux \
 && rm -rf /src
# O loader tem outro nome em cada arquitetura (ld-linux-x86-64.so.2, ld-linux-aarch64.so.1): o binário aponta para o
# ld.so, que leva ao que veio do ldd. Camada à parte para não refazer a compilação acima.
RUN cd /opt/pcsx-redux/lib && ln -sf "$(basename "$(ls ld-linux-*.so.*)")" ld.so \
 && patchelf --set-interpreter /opt/pcsx-redux/lib/ld.so /opt/pcsx-redux/bin/pcsx-redux

# O kit: só as pastas que o worker copia, sem sistema embaixo.
FROM scratch AS kit
COPY --from=ps1-ghidra /opt/java/openjdk /jdk-21
COPY --from=ps1-ghidra /opt/ghidra /ghidra
COPY --from=ps1-iso /opt/mkpsxiso/bin/ /mkpsxiso/bin/
COPY --from=ps1-emu /opt/pcsx-redux /pcsx-redux
