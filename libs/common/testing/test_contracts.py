import json
from pathlib import Path
from agent.schemas import TripState
from common.grpc import SCHEMA_VERSION
from common.generated import agent_pb2, parsing_pb2


def test_trip_schema_is_generated_from_model():
    path = Path(__file__).resolve().parents[3] / "api/schemas/trip_state.schema.json"
    schema = json.loads(path.read_text())
    schema.pop("$schema")
    assert schema == TripState.model_json_schema()


def test_proto_preserves_integer_prices_and_version():
    state = {"price": 9007199254740993, "version": 7}
    message = agent_pb2.TurnRequest(state_json=json.dumps(state), state_version=7, schema_version=SCHEMA_VERSION)
    restored = agent_pb2.TurnRequest.FromString(message.SerializeToString())
    assert restored.state_version == 7
    assert json.loads(restored.state_json) == state
    assert isinstance(json.loads(restored.state_json)["price"], int)
    assert parsing_pb2.Query(visas=["schengen"]).visas == ["schengen"]
