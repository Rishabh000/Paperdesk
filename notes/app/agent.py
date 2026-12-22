# ruff: noqa
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Deterministic Google ADK agent for filing and retrieving research."""
import json
import os
from typing import Literal

import psycopg
from google.adk.agents import BaseAgent
from google.adk.apps import App
from google.adk.events import Event
from google.genai import types
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS research_notes (
    owner TEXT NOT NULL,
    note_id TEXT NOT NULL,
    body TEXT NOT NULL,
    filed TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY(owner, note_id)
)
"""


class Request(BaseModel, extra="forbid"):
    action: Literal["file", "list"]
    owner: str = Field(pattern=r"^[a-f0-9]{64}$")
    body: str = Field(default="", max_length=8000)
    note_id: str = Field(default="", pattern=r"^([a-f0-9]{64})?$")


async def handle(request: Request):
    async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as conn:
        if request.action == "file":
            if not request.body.strip() or not request.note_id:
                raise ValueError("Missing research note")
            await conn.execute(
                "INSERT INTO research_notes(owner, note_id, body) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (request.owner, request.note_id, request.body),
            )
            return {"filed": request.note_id}
        cursor = await conn.execute(
            "SELECT body, filed FROM research_notes WHERE owner = %s ORDER BY filed DESC LIMIT 20",
            (request.owner,),
        )
        return {"notes": [{"body": body, "filed": filed.isoformat()} async for body, filed in cursor]}


class NotesAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        request = Request.model_validate_json(ctx.user_content.parts[0].text)
        result = await handle(request)
        yield Event(author=self.name, content=types.Content(
            role="model", parts=[types.Part(text=json.dumps(result))]
        ))


root_agent = NotesAgent(name="research_notes", description="File or list a profile's synthetic research notes.")
app = App(name="notes", root_agent=root_agent)
