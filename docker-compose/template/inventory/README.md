# inventory

one UniTAO Inventory Service, as its own compose project. it is deployed by `script/unitao_deploy.sh` from the UniTAO repository (see its `docker-compose/README.md`); the template is not run where it is.

an Inventory Service aggregates the Data Services of one system: it registers them, syncs their schemas and answers cross-Data-Service queries. its own records (registered Data Services, referrals, subscriptions) live in MongoDB, in its own database. the answers given at deploy time are in `.env` and `config/config.json` (both mode 600, the config holds the MongoDB password).

```
docker-compose.yml   the compose project
.env                 instance name, port, networks, image (the answers unitao_deploy.sh asked)
config/              config.json
logs/
```

`docker compose up -d` starts it (pulling a newer `latest` when the tag moved), `docker compose restart` restarts with the running image, `docker compose down` removes the container; the directory and the database stay until you delete them. a system has one Inventory Service, deployed before its Data Services (see the repository's `docker-compose/README.md`).
