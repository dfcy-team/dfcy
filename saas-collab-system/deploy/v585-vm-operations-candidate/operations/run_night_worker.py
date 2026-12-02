"""Run source-consistent isolated replenishment containers."""
import argparse
import fcntl
import json
import os
import subprocess

BACKEND = "production-backend-1"
WORKER = "production-replenishment-daily"

def checked(args, **kwargs):
    return subprocess.check_output(args, timeout=120, **kwargs)

def copy_tree(source, destination):
    producer = subprocess.Popen(["docker", "cp", source, "-"], stdout=subprocess.PIPE)
    try:
        consumer = subprocess.run(["docker", "cp", "-", destination], stdin=producer.stdout,
                                  capture_output=True, timeout=120)
        producer.stdout.close()
        producer.wait(timeout=120)
        if producer.returncode or consumer.returncode:
            raise RuntimeError("Runtime source copy failed")
    finally:
        if producer.poll() is None:
            producer.kill()
            producer.wait()

def run(validate=False):
    name = WORKER + ("-validate" if validate else "")
    with open("/var/lock/dfcy-production-deploy.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        config = json.loads(checked(["docker", "inspect", BACKEND]))[0]
        networks = config["NetworkSettings"]["Networks"]
        if len(networks) != 1 or not config["State"]["Running"]:
            raise RuntimeError("Backend must be running on one network")
        environment = os.environ.copy()
        args = ["docker", "create", "--name", name, "--network", next(iter(networks)),
                "--cpus", "0.75", "--memory", "1536m", "--volumes-from", BACKEND + ":ro",
                "--workdir", "/tmp", "--env", "PYTHONPATH=/tmp:/app", "--entrypoint", "python" if validate else "celery"]
        for item in config["Config"]["Env"]:
            key, separator, value = item.partition("=")
            if separator:
                environment[key] = value
                args.extend(["--env", key])
        command = ['-B', 'manage.py', 'shell', '-c', "from config.celery import app; app.loader.import_default_modules(); from django.core.management import call_command; call_command('check'); assert 'apps.supply_chain.tasks.run_replenishment_calculation' in app.tasks; print('replenishment task registered')"] if validate else [
            "-A", "config", "worker", "--pool=prefork", "--concurrency=1",
            "--prefetch-multiplier=1", "--queues=replenishment-daily",
            "--hostname=replenishment-daily@%h", "--loglevel=INFO"]
        created = False
        try:
            checked(args + [config["Image"]] + command, env=environment)
            created = True
            for path in ("apps", "config", "manage.py"):
                copy_tree(BACKEND + ":/app/" + path, name + ":/tmp/")
            current = json.loads(checked(["docker", "inspect", BACKEND]))[0]
            if current["Id"] != config["Id"] or current["Image"] != config["Image"]:
                raise RuntimeError("Backend changed during runtime copy")
            result = subprocess.run(["docker", "start", "--attach", name])
            state = json.loads(checked(["docker", "inspect", name]))[0]["State"]
            if result.returncode or state["ExitCode"]:
                raise RuntimeError("Validation or worker failed")
        finally:
            if created:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=40)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--validate", action="store_true")
    run(parser.parse_args().validate)
