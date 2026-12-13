"""Run the central allocator and reliable Outbox publisher independently of the API."""
import os

os.environ["LYRA_PROCESS_ROLE"] = "scheduler"
os.environ["LYRA_WORKER_MODE"] = "external"
os.environ["LYRA_EXECUTION_DISPATCH"] = "central"


def main():
    from app.main import create_scheduler_service
    service = create_scheduler_service()
    try:
        service.run_forever()
    except KeyboardInterrupt:
        service.stop()


if __name__ == "__main__":
    main()
