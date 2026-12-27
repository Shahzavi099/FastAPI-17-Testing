import os
from collections.abc import AsyncGenerator

os.environ["DATABASE_URL"] = (
    "postgresql+psycopg://bloguser:blogpass@localhost/test_blog"
)
os.environ["S3_BUCKET_NAME"] = "test-bucket"
os.environ["SECRET_KEY"] = "test-secret-key-for-testing-only"

os.environ["S3_ACCESS_KEY_ID"] = "testing"
os.environ["S3_SECRET_ACCESS_KEY"] = "testing"
os.environ["S3_REGION"] = "us-east-1"

os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ["AWS_DEFAULT_REGION"] = "us-east-1"

import boto3
import pytest
from httpx import ASGITransport, AsyncClient
from moto import mock_aws
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import Base, get_db
from main import app

pytest_plugins = ["anyio"]


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def test_engine():
    engine = create_async_engine(
        os.environ["DATABASE_URL"],
        poolclass=NullPool,
    )
    return engine


@pytest.fixture(scope="session")
async def setup_database(test_engine):
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

    await test_engine.dispose()


@pytest.fixture
async def db_session(
    test_engine,
    setup_database,
) -> AsyncGenerator[AsyncSession]:
    conn = await test_engine.connect()
    trans = await conn.begin()

    test_async_session = async_sessionmaker(
        bind=conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    async with test_async_session() as session:
        try:
            yield session
        finally:
            await session.close()
            await trans.rollback()
            await conn.close()


@pytest.fixture
def mocked_aws():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=os.environ["S3_BUCKET_NAME"])
        yield s3


@pytest.fixture
async def client(
    db_session: AsyncSession,
    mocked_aws,
) -> AsyncGenerator[AsyncClient]:

    async def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac

    app.dependency_overrides.clear()

# pytest starts
#     |
#     v
# setup_database()
#     |
#     | Create tables
#     |
#     v
# yield  <---------------------- PAUSED
#     |
#     v
# db_session() [Test 1]
#     |
#     | Create connection
#     | Start transaction
#     | Create session
#     |
#     v
# yield session
#     |
#     v
# Test 1 executes
#     |
#     v
# db_session resumes
#     |
#     | Close session
#     | Rollback transaction
#     | Close connection
#     |
#     v
# db_session ends
#     |
#     v
# db_session() [Test 2]
#     |
#     v
# Test 2 executes
#     |
#     v
# db_session cleanup
#     |
#     v
# db_session() [Test 3]
#     |
#     v
# Test 3 executes
#     |
#     v
# db_session cleanup
#     |
#     v
# All tests finished
#     |
#     v
# setup_database resumes
#     |
#     | Drop tables
#     | Dispose engine
#     |
#     v
# pytest ends

# Test starts
#     |
#     v
# client fixture starts
#     |
#     | Receives db_session from db_session fixture
#     | Receives mocked_aws from mocked_aws fixture
#     |
#     v
# Define override_get_db()
#     |
#     | This returns the test database session
#     |
#     v
# app.dependency_overrides[get_db] = override_get_db
#     |
#     | Replace the original get_db dependency
#     | with the test version
#     |
#     v
# Create AsyncClient
#     |
#     | ASGITransport(app=app)
#     | Connects HTTPX directly to FastAPI
#     | No Uvicorn server required
#     |
#     v
# yield ac
#     |
#     | Give HTTPX client to the test
#     |
#     v
# Test executes
#     |
#     | await client.post("/api/users", json={...})
#     |
#     v
# HTTPX creates an HTTP request
#     |
#     v
# ASGITransport receives the request
#     |
#     | Passes it directly to the FastAPI ASGI application
#     |
#     v
# FastAPI processes the request
#     |
#     | Finds the matching route
#     | Validates request data
#     | Resolves dependencies
#     |
#     v
# Depends(get_db)
#     |
#     | FastAPI checks dependency_overrides
#     |
#     v
# override_get_db() executes
#     |
#     | Yields the test db_session
#     |
#     v
# API endpoint executes
#     |
#     | Uses test database session
#     | Performs database operations
#     |
#     v
# FastAPI creates response
#     |
#     v
# ASGITransport returns response to HTTPX
#     |
#     v
# Test receives response
#     |
#     | response.status_code
#     | response.json()
#     |
#     v
# Test finishes
#     |
#     v
# client fixture resumes after yield
#     |
#     | AsyncClient closes
#     | dependency_overrides.clear()
#     |
#     v
# client fixture ends

# TestClient:
# Use when the test only needs to send API requests and check responses.
# It can test both sync and async FastAPI endpoints.

# AsyncClient + ASGITransport:
# Use when the test itself needs async operations (await).
# For example, directly querying an async database using SQLAlchemy.


# Fixtures in conftest.py:
# Pytest discovers and provides them automatically.
# No import required.

# Normal helper functions in conftest.py:
# Import them explicitly when needed.

async def create_test_user(
    client: AsyncClient,
    username: str = "testuser",
    email: str = "test@example.com",
    password: str = "testpassword123",
) -> dict:
    response = await client.post(
        "/api/users",
        json={
            "username": username,
            "email": email,
            "password": password,
        },
    )
    assert response.status_code == 201, f"Failed to create user: {response.text}"
    return response.json()


async def login_user(
    client: AsyncClient,
    email: str = "test@example.com",
    password: str = "testpassword123",
) -> str:
    response = await client.post(
        "/api/users/token",
        data={
            "username": email,
            "password": password,
        },
    )
    assert response.status_code == 200, f"Failed to login: {response.text}"
    return response.json()["access_token"]


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
