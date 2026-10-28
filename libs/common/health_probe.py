"""Проверка стандартного gRPC health protocol для контейнера."""
import sys
import grpc
from grpc_health.v1 import health_pb2, health_pb2_grpc

target = next((s.split("=", 1)[1] for s in sys.argv[1:] if s.startswith("-addr=")), "localhost:50051")
with grpc.insecure_channel(target) as connection:
    result = health_pb2_grpc.HealthStub(connection).Check(health_pb2.HealthCheckRequest(), timeout=2)
    raise SystemExit(0 if result.status == health_pb2.HealthCheckResponse.SERVING else 1)
