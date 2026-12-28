# Citus

[![Image Size](https://images.microbadger.com/badges/image/citusdata/citus.svg)][image size]
[![Release](https://img.shields.io/github/release/citusdata/docker.svg)][release]
[![License](https://img.shields.io/github/license/citusdata/docker.svg)][license]

Citus is a PostgreSQL-based distributed RDBMS. For more information, see the [Citus Data website][citus data].

## Function

This image provides a single running Citus instance (atop PostgreSQL 18.7 by default), using standard configuration values. Citus 15 supports PostgreSQL 17, 18, and 19; the `postgres_17`, `postgres_18`, and `postgres_19` image tags select those variants. The `alpine` image also uses PostgreSQL 18.7. It is based on [the official PostgreSQL image][docker-postgres], so be sure to consult that image’s documentation for advanced configuration options (including non-default settings for e.g. `PGDATA` or `POSTGRES_USER`).

Just like the standard PostgreSQL image, this image exposes port `5432`. In other words, all containers on the same Docker network should be able to connect on this port, and exposing it externally will permit connections from external clients (`psql`, adapters, applications).

## Usage

Since Citus is intended for use within a cluster, there are many ways to deploy it. This repository provides configuration to permit two kinds of deployment: local (standalone) or local (with workers).

### Standalone Use

If you just want to run a single Citus instance, it’s pretty easy to get started:

```bash
docker run --name citus_standalone -p 5432:5432 -e POSTGRES_PASSWORD=<postgres_password> citusdata/citus
```

You should change '<postgres_password>' with a password you want. You should now be able to connect to `127.0.0.1` on port `5432` using e.g. `psql` to run a few commands (see the Citus documentation for more information).

```bash
psql -h 127.0.0.1 -p 5432 -U postgres
```
Password will be requested and you should enter the password you provided as parameter 'POSTGRES_PASSWORD' in the previous step (<postgres_password>)
As with the PostgreSQL image, the default `PGDATA` directory will be mounted as a volume, so it will persist between restarts of the container. But while the above _will_ get you a running Citus instance, it won’t have any workers to exercise distributed query planning. For that, you may wish to try the included [`docker-compose.yml`][compose-config] configuration.

#### Nightly Image

In addition to the `latest` (release) tag and the major-, minor-, and patch-specific tags, the `Dockerfile` in the `nightly` directory builds a tagged image with the latest Citus nightly (from the Citus `master` branch).

### Docker Compose

The included `docker-compose.yml` file provides an easy way to get started with a Citus cluster, complete with multiple workers. Just copy it to your current directory and run:

```bash
docker-compose -p citus up

# Creating network "citus_default" with the default driver
# Creating citus_worker_1
# Creating citus_master
# Creating citus_config
# Attaching to citus_worker_1, citus_master, citus_config
# worker_1    | The files belonging to this database system will be owned by user "postgres".
# worker_1    | This user must also own the server process.
# ...
```

That’s it! As with the standalone mode, you’ll want to find your `docker-machine ip` if you’re using that technology, otherwise, just connect locally to `5432`. By default, you’ll only have one worker:

```sql
SELECT master_get_active_worker_nodes();

--  master_get_active_worker_nodes
-- --------------------------------
--  (citus_worker_1,5432)
-- (1 row)
```

But you can add more workers at will using `docker-compose scale` in another tab. For instance, to bring your worker count to five…

```bash
docker-compose -p citus up --scale worker=5

# Creating and starting 2 ... done
# Creating and starting 3 ... done
# Creating and starting 4 ... done
# Creating and starting 5 ... done
```

```sql
SELECT master_get_active_worker_nodes();

--  master_get_active_worker_nodes
-- --------------------------------
--  (citus_worker_5,5432)
--  (citus_worker_1,5432)
--  (citus_worker_3,5432)
--  (citus_worker_2,5432)
--  (citus_worker_4,5432)
-- (5 rows)
```

If you inspect the configuration file, you’ll find that there is a container that is neither a master nor worker node: `citus_config`. It simply listens for new containers tagged with the worker role, then adds them to the config file in a volume shared with the master node. If new nodes have appeared, it calls `master_initialize_node_metadata` against the master to repopulate the node table. See Citus’ [`workerlist-gen`][workerlist-gen] repo for more details.

You can stop your cluster with `docker-compose -p citus down`.

## Updating PostgreSQL Minor Versions

Dockerfiles in this repository are rendered from `pkgvars` and the templates in
`citusdata/tools`. To bump a PostgreSQL minor version:

1. Update the matching `postgres_<major>_version` entry in `pkgvars`.
2. Re-render the Dockerfiles using `citusdata/tools` (with the parent of your
   `tools` checkout on `PYTHONPATH`):

   ```bash
   python -m tools.packaging_automation.update_docker \
     --exec_path /path/to/docker \
     --render_only
   ```

3. Commit `pkgvars` and the updated Dockerfiles, then open a pull request.

CI checks every pull request against the rendered output. For Citus release
updates, see `citusdata/tools/packaging_automation/docker_release_policy.py`.
For the full Docker release process, see the
[Docker release guide][docker-release-guide] in `citusdata/citus`.

### Rolling Back a Release

To roll back a Citus release, open a pull request that reverts its release pull
request. The revert also restores `docker-compose.yml` and `CHANGELOG.md`. After
it merges to `master`, the push workflow publishes the older version to Docker Hub.
If the release also changed workflows, as a new major version does, the revert may
have conflicts to fix by hand.

To roll back only a PostgreSQL minor version, follow the PostgreSQL steps above with
the older version. This updates the main tags (`latest`, `alpine`, and
`postgres_<major>`), not the versioned ones. Versioned tags such as `X.Y.Z` keep the
PostgreSQL minor version they were built with until a new release, package revision,
or Citus rollback publishes them again.

CI warns when a pull request moves a version backwards. That warning is expected
on a rollback and does not fail the check.

## License

The following license information (and associated [LICENSE][license] file) apply _only to the files within **this** repository_. Please consult Citus’s own repository for information regarding its licensing.

Copyright © 2016–2017 Citus Data, Inc.

Licensed under the Apache License, Version 2.0 (the “License”); you may not use this file except in compliance with the License. You may obtain a copy of the License at http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an “AS IS” BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific language governing permissions and limitations under the License.

[image size]: https://microbadger.com/images/citusdata/citus
[release]: https://github.com/citusdata/docker/releases/latest
[license]: LICENSE
[citus data]: https://www.citusdata.com
[docker-postgres]: https://hub.docker.com/_/postgres/
[compose-config]: docker-compose.yml
[workerlist-gen]: https://github.com/citusdata/workerlist-gen
[docker-release-guide]: https://github.com/citusdata/citus/blob/main/.github/skills/citus-release-process/references/docker.md
