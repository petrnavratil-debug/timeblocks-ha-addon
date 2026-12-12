ARG BUILD_FROM=python:3.12-alpine
FROM ${BUILD_FROM}

WORKDIR /opt/timeblocks

RUN apk add --no-cache tzdata

COPY app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

EXPOSE 8099

ENTRYPOINT []
CMD [ "/run.sh" ]
