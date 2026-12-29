"""默认用本地线程消费，也可配置独立的 Celery worker。"""
import logging
from threading import Event, Thread

from celery import Celery

from app.core import config
from app.services import import_service as jobs


TESTING = config.DB_CONFIG["dbname"] == "paperops_test"
broker = "memory://" if TESTING else f"redis://{config.BROKER_HOST}:{config.BROKER_PORT}/0"
celery_app = Celery("paperops", broker=broker)
celery_app.conf.update(task_default_queue="paperops.imports", task_ignore_result=True,
                       accept_content=["json"], worker_prefetch_multiplier=1,
                       broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 2})


@celery_app.task(name="paperops.import", acks_late=True)
def import_one(job_id, token):
    try:
        jobs.process(job_id, token)
    except Exception:
        logging.warning("import_worker_unavailable")


wake = Event()


def dispatch():
    job = jobs.reserve()
    if not job:
        return False
    args = (job["id"], job["token"])
    if config.IMPORT_MODE == "celery":
        try:
            import_one.apply_async(args=args, retry=False)
        except Exception:
            jobs.finish(*args, "queued", "消息服务未连接，稍后重试", 20)
            return False
    else:
        jobs.process(*args)
    return True


def start():
    stop = Event()

    def loop():
        while not stop.is_set():
            try:
                if dispatch():
                    continue
            except Exception:
                logging.warning("import_dispatch_unavailable")
            wake.wait(5)
            wake.clear()

    thread = Thread(target=loop, name="paperops-import", daemon=True)
    if not TESTING:
        thread.start()

    def shutdown():
        stop.set()
        wake.set()
        if thread.is_alive():
            thread.join(timeout=2)

    return shutdown
