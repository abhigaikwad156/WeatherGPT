import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Lock
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import get_current_user
from app.api.v1.routes import conversations as conversation_route
from app.conversation.intents import WeatherIntent
from app.domain.models import Conversation, Message, MessageRole, User
from app.main import create_app


def test_chat_stream_emits_deltas_and_complete_contract(monkeypatch) -> None:
    user_id = uuid4()
    conversation = Conversation(id=uuid4(), user_id=user_id, language="en")
    message = Message(
        id=uuid4(),
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT,
        content="Hello there.",
        created_at=datetime.now(UTC),
    )

    class Session:
        def commit(self) -> None:
            pass

        def refresh(self, _message: Message) -> None:
            pass

        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    def handle(_session, _user_id, _request, *, stream_callback, **_kwargs):
        stream_callback("Hello ")
        stream_callback("there.")
        return conversation, message, WeatherIntent.UNKNOWN, None

    monkeypatch.setattr(conversation_route, "SessionLocal", Session)
    monkeypatch.setattr(conversation_route, "handle_message", handle)
    app = create_app()
    app.state.request_limiter.first_blocked = lambda _checks: None
    app.dependency_overrides[get_current_user] = lambda: User(
        id=user_id,
        email="farmer@example.com",
        password_hash="unused",
        display_name="Farmer",
        is_active=True,
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/conversations/messages/stream",
            json={"content": "Hello", "language": "en"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        (line[7:], json.loads(data[6:]))
        for frame in response.text.strip().split("\n\n")
        for line, data in [frame.splitlines()]
    ]
    assert events[0] == ("token", {"text": "Hello "})
    assert events[1] == ("token", {"text": "there."})
    assert events[2][0] == "complete"
    assert events[2][1]["conversationId"] == str(conversation.id)
    assert events[2][1]["message"]["content"] == "Hello there."


def test_chat_stream_handles_concurrent_requests_with_separate_sessions(monkeypatch) -> None:
    user_id = uuid4()
    lock = Lock()
    active_requests = 0
    maximum_active_requests = 0
    session_ids: set[int] = set()

    class Session:
        def commit(self) -> None:
            pass

        def refresh(self, _message: Message) -> None:
            pass

        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    def create_session() -> Session:
        session = Session()
        with lock:
            session_ids.add(id(session))
        return session

    def handle(session, _user_id, request, *, stream_callback, **_kwargs):
        nonlocal active_requests, maximum_active_requests
        with lock:
            active_requests += 1
            maximum_active_requests = max(maximum_active_requests, active_requests)
        try:
            time.sleep(0.05)
            stream_callback(request.content)
            conversation = Conversation(id=uuid4(), user_id=user_id, language="en")
            message = Message(
                id=uuid4(),
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT,
                content=request.content,
                created_at=datetime.now(UTC),
            )
            return conversation, message, WeatherIntent.UNKNOWN, None
        finally:
            with lock:
                active_requests -= 1

    monkeypatch.setattr(conversation_route, "SessionLocal", create_session)
    monkeypatch.setattr(conversation_route, "handle_message", handle)
    app = create_app()
    app.state.request_limiter.first_blocked = lambda _checks: None
    app.dependency_overrides[get_current_user] = lambda: User(
        id=user_id,
        email="farmer@example.com",
        password_hash="unused",
        display_name="Farmer",
        is_active=True,
    )

    with TestClient(app) as client:
        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(
                executor.map(
                    lambda index: client.post(
                        "/api/v1/conversations/messages/stream",
                        json={"content": f"question {index}", "language": "en"},
                    ),
                    range(4),
                )
            )

    assert all(response.status_code == 200 for response in responses)
    assert maximum_active_requests > 1
    assert len(session_ids) == 4
