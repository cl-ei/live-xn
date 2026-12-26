DOCKER_IMAGE="${DOCKER_IMAGE:-calom1992/ng-auto-fresh-ssl:v1}"
ACME_EMAIL="${ACME_EMAIL:-admin@example.com}"

docker build --no-cache \
    --build-arg "ACME_EMAIL=${ACME_EMAIL}" \
    -t "${DOCKER_IMAGE}" \
    .
