# dataservice

one UniTAO Data Service, as its own compose project. it is deployed by `script/unitao_deploy.sh` from the UniTAO repository (see its `docker-compose/README.md`); the template is not run where it is.

the data lives in MongoDB, in its own database. the instance starts with the default `local` vDS only; `script/unitao_vds.sh` adds `shared` and `mirrored` vDS later (they need a Communication Channel). the answers given at deploy time are in `.env` and `config/config.json` (both mode 600, the config holds the MongoDB password); `config/state.json` holds runtime state the Data Service keeps across restarts.

```
docker-compose.yml   the compose project
.env                 instance name, port, networks, image (the answers unitao_deploy.sh asked)
config/              config.json, state.json
data/                clones of git channels
channel/             the channel directory, until unitao_vds.sh is given another one
logs/
```

`docker compose up -d` starts it (pulling a newer `latest` when the tag moved), `docker compose restart` restarts with the running image, `docker compose down -v` removes the container and the ssh key volume; the directory and the database stay until you delete them.

the container runs as `UNITAO_UID` / `UNITAO_GID` from `.env`, so its files are yours. the ssh key it generates for git channels is in the named volume `ssh` (`ssh.dir` = `/opt/UniTAO/ssh`), not in this directory; its public key is printed by `unitao_vds.sh add` when it cannot read a repository, and is in `config/state.json`.
