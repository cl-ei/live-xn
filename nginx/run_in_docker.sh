DOCKER_IMAGE="${DOCKER_IMAGE:-calom1992/ng-auto-fresh-ssl:v1}"
DOCKER_NAME="${DOCKER_NAME:-nginx-cl}"

: "${Ali_Key:?Ali_Key is required; export it in ~/.zshrc}"
: "${Ali_Secret:?Ali_Secret is required; export it in ~/.zshrc}"

existed=$(docker inspect --format '{{.State.Running}}' ${DOCKER_NAME} 2> /dev/null)
if [ "${existed}" == "true" ]
then
  docker stop ${DOCKER_NAME}
  docker rm ${DOCKER_NAME} > /dev/null 2>&1
fi

# acme 状态存储目录
mkdir -p /share/backup_minio/cer_ref

docker run -itd \
    --name ${DOCKER_NAME} \
    --cpus=1.0 \
    --memory=512m \
    --memory-reservation=256m \
    --memory-swap=512m \
    --pids-limit=200 \
    --log-driver json-file \
    --log-opt max-size=10m \
    --log-opt max-file=2 \
    --log-opt compress=true \
    --net host \
    --restart=unless-stopped \
    -e Ali_Key \
    -e Ali_Secret \
    -v "${PWD}/nginx.conf":/usr/local/nginx/conf/nginx.conf:ro \
    -v /share/backup_minio/cer_ref:/cer_ref \
    -v /share/supernas:/share/supernas \
	${DOCKER_IMAGE}
