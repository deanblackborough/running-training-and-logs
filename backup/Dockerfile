# The backup program: one static binary in an image with nothing else in it. It is a separate image
# from the app on purpose, so a bad build or a bad setting in one cannot stop the other.
# docs/backup-service-plan.md says why.
#
# The Go build runs on the machine that builds the image and cross-compiles for the machine the
# image is for (--platform and TARGETARCH below), so building for an x86-64 NAS from an Apple
# silicon Mac needs no emulation: `docker build --platform linux/amd64 backup`.
#
# BUILDPLATFORM, TARGETOS and TARGETARCH are set by BuildKit, which Compose uses unless the Docker
# on the machine is old enough not to have it. The old builder sets none of them: the :- gives
# BUILDPLATFORM a value (a NAS is x86-64), and an empty GOOS and GOARCH mean "this machine", which
# is right when it builds where it runs. Without that it stops at this line ("failed to parse
# platform").
FROM --platform=${BUILDPLATFORM:-linux/amd64} golang:1.27.5-alpine AS build
ARG TARGETOS
ARG TARGETARCH
WORKDIR /src

# The dependencies first, so this layer is rebuilt only when go.mod or go.sum change. go.sum makes
# the download fail if what comes back is not what was recorded.
COPY go.mod go.sum ./
RUN go mod download

COPY . .
# CGO_ENABLED=0 is what makes it a static binary that runs in an empty image. -trimpath keeps the
# builder's folder names out of it, and -s -w leaves out debugging tables to make it smaller.
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH \
    go build -trimpath -ldflags="-s -w" -o /out/runlog-backup ./cmd/runlog-backup \
    && mkdir -p /out/data /out/backups /out/tmp \
    && chmod 1777 /out/tmp

FROM scratch
# The program, the mount points, and a /tmp for the restore check. They are copied as one tree,
# not one by one, because copying a folder by itself would make /tmp 0755 and not 1777, and
# Docker gives a tmpfs mounted over a folder that folder's permissions: the weekly restore check
# then cannot write to it as anyone but root (compose mounts a tmpfs over /tmp).
COPY --from=build /out/ /

# Where compose mounts the database (read-only) and the backups. Time zone data is inside the
# binary, so TZ=Europe/London works with nothing else in the image.
ENV RUNLOG_DATA_DIR=/data \
    RUNLOG_BACKUPS_DIR=/backups

# Not root, even when run without compose (which sets RUNLOG_UID and RUNLOG_GID instead).
USER 1000:1000

ENTRYPOINT ["/runlog-backup"]
CMD ["schedule"]

# Unhealthy if the last backup failed, the last restore check failed, or the newest backup is
# older than 36 hours. A new install backs up as soon as it starts, and the check is only a look at
# two files, so it runs every minute and a new install shows healthy after the first one.
HEALTHCHECK --interval=1m --timeout=10s --start-period=1m --retries=2 \
    CMD ["/runlog-backup", "status"]
