# Files

A `StoredFile` field keeps a file in GridFS, the file store that is part of MongoDB. The document holds only the facts about the file. The bytes live in GridFS.

```python
from typing import Annotated

from beanie import Document
from beanie.fields import FileRule, StoredFile


class User(Document):
    name: str
    avatar: Annotated[StoredFile, FileRule(max_size=5_000_000)] = (
        StoredFile()
    )
```

Every `StoredFile` field needs a `FileRule` with a positive `max_size`, in bytes. `init_beanie` refuses a class whose field has none (also when the field is optional, in a list or in a nested model), with the hint `Add FileRule(max_size=...)`. Beanie sets no default limit and does not guess one: the class says how big a file may be.

The field is never `None`. A new document has an empty `StoredFile`, and an empty one is falsy:

```python
user = User(name="Ann")
bool(user.avatar)  # False, there is no file yet
```

## Upload

`upload` writes the file into GridFS and fills the field. `save` then writes the facts into the document.

```python
await user.avatar.upload(data, filename="me.png")
await user.save()

user.avatar.filename  # "me.png"
user.avatar.content_type  # "image/png", guessed from the name; pass content_type= to set it
user.avatar.size  # number of bytes
```

`data` is bytes, or an iterator of bytes, plain or async. A request body is an async iterator, so a big file goes into GridFS piece by piece and never sits in memory whole:

```python
from fastapi import FastAPI, Request

app = FastAPI()


@app.put("/users/{user_id}/avatar")
async def put_avatar(user_id: str, request: Request):
    user = await User.get(user_id)
    await user.avatar.upload(request.stream(), filename="avatar")
    await user.save()
```

The document stores this and nothing more:

```python
{
    "avatar": {
        "id": ObjectId("..."),
        "filename": "me.png",
        "content_type": "image/png",
        "size": 12345,
    }
}
```

## Read

```python
data = await user.avatar.read()  # the whole file in memory
head = await user.avatar.head(8)  # the first bytes, for a check of the type

async for piece in user.avatar.stream():  # in pieces
    ...

await user.avatar.download_to(
    sink
)  # any object with write(), plain or async
```

A stream can go straight into a response, so a big file is sent as it is read:

```python
from fastapi.responses import StreamingResponse


@app.get("/users/{user_id}/avatar")
async def get_avatar(user_id: str):
    user = await User.get(user_id)
    return StreamingResponse(
        user.avatar.stream(), media_type=user.avatar.content_type
    )
```

The content type is what the caller sent, or a guess from the file name, so a visitor can store a page of script under the name `me.png`. Do not show an uploaded file inline in the browser: send it with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`, or only for a list of types you checked.

Reading an empty field raises `FileNotAttachedError`. If the document names a file that GridFS does not have, `read` raises `FileMissingError`.

## The size limit

`FileRule(max_size=...)` is in bytes. A stream is cut the moment it passes the limit, the part that was written is removed, and `FileTooLargeError` is raised. The field keeps the file it had.

```python
try:
    await user.avatar.upload(request.stream(), filename="avatar")
except FileTooLargeError:
    ...
```

Every `StoredFile` field must declare `FileRule(max_size=...)` with a positive byte limit (`init_beanie()` raises `InitError` otherwise). Size is the only rule the field enforces. What a file may be is for your application, see below.

## What happens to the files

- **Replace.** A new `upload` on a field that has a file keeps the old file until the document is saved. The save removes it. If you never save, the old file stays and the document still names it.
- **Remove a file.** `await user.avatar.delete()` removes the file from GridFS at once and empties the field. Save the document to write the empty field.
- **Delete the document.** `await user.delete()` removes its files too. Deleting with a `BulkWriter`, `delete_many` and `delete_all` do not remove files, because Beanie does not load the documents. Use `remove_orphans` for those.
- **Soft delete** keeps the files, since the document stays.

## Orphans

A file whose document is never saved, or that a bulk delete left behind, is an orphan. It takes space and nothing names it. `remove_orphans` finds the files of a model that no document names and removes them:

```python
removed = await StoredFile.remove_orphans(User)
```

The files of one collection live in one bucket, so a file counts as named when a document of any class of the collection names it. For a [class family](multi-model.md) (a root and its members) the call reads the file fields of the whole family, whichever class you pass: `remove_orphans(Car)` and `remove_orphans(Vehicle)` do the same, and the files of `Bike` stay. A class that `init_beanie` did not set up is refused with a `CollectionNotInitializedError` and nothing is removed, because the classes that share its collection are not known. The same for a member of the family that was not given to `init_beanie`: its files would look like orphans, so give every class of the family to `init_beanie` first.

A file younger than an hour is left alone, because it may be on its way to a save. Give `older_than=` (seconds) to change that. Run it from time to time, for example from a scheduled job.

## Check a file

Beanie stores files. It does not decide what a file may be, because that depends on your service. Use what you already have.

The facts (name, type, size) are checked with a pydantic validator:

```python
from pydantic import field_validator


class User(Document):
    avatar: Annotated[StoredFile, FileRule(max_size=5_000_000)] = (
        StoredFile()
    )

    @field_validator("avatar")
    @classmethod
    def only_png(cls, value: StoredFile) -> StoredFile:
        if value and value.content_type != "image/png":
            raise ValueError("only png")
        return value
```

The content is checked in an action that reads the file:

```python
from beanie.actions import Insert, Replace, before_event


class User(Document):
    avatar: Annotated[StoredFile, FileRule(max_size=5_000_000)] = (
        StoredFile()
    )

    @before_event(Insert, Replace)
    async def real_png(self):
        if self.avatar and not (await self.avatar.head(4)).startswith(
            b"\x89PNG"
        ):
            raise ValueError("not a png")
```

The content check runs when the document is saved, so a file that fails it is already in GridFS. It is an orphan until `remove_orphans` runs. To check before anything is written, read the body, check it, and only then call `upload` with the bytes.

## The facts come from the upload

`id`, `size` and `content_type` are set by `upload` and by reading a row from the database. They are never taken from the input of a request: a client that sends them could name the file of another user. A `StoredFile` that arrives with one of them is refused with an error that says what to send:

```python
User.model_validate(
    {"name": "Ann", "avatar": {"id": "64f0...", "filename": "x"}}
)
# ValidationError: id is set by upload, not by input
# hint: Send only filename, and put the file in with the upload of the field
```

Send only `filename` in the body, and put the file in with `upload`. A row that you read yourself, for example with the driver, is validated with the context that Beanie passes when it reads a document:

```python
User.model_validate(row, context={"beanie_stored": True})
```

The file object of another document is refused the same way: its `id` would let this document read, and remove, the file of that one. Upload the file again, or send only `filename`:

```python
User(name="Bob", avatar=other.avatar)
# ValidationError: id is set by upload, not by input
```

A copy of a document that holds a file (`model_copy()` or `deepcopy`) holds the file of the first document, so `insert()` of the copy is refused with the same error. Make the new document without the file and `upload` into it.

The error is a `ModelError` inside the `ValidationError` (its `ctx["error"]`), with `beanie_hint` and `beanie_code` `stored_file_input`.

## Limits

- Only fields of the document itself are files. A `StoredFile` inside a nested model or a list is not bound to its document, and `upload` on it raises `FileNotAttachedError`.
- The field type is `StoredFile`, not `StoredFile | None`.
- Do not share one `StoredFile` object between two documents. Each field owns its file.
- If your model defines `model_post_init`, call `super().model_post_init(context)` in it. That is where the fields learn their document.
- GridFS is not part of a transaction. Writes and deletes inside an open transaction do not remove old GridFS files before commit (so a rollback or write-conflict retry cannot destroy live bytes); files uploaded in a rolled-back transaction or replaced/deleted inside a committed transaction stay as orphans until `StoredFile.remove_orphans` removes them.

## Where the bytes are

Each model has its own bucket, named after its collection: the collection `users` uses `users_files.files` and `users_files.chunks`. The bucket is in the database of the document, also when you use a `Database` block.

## In the admin panel

The page of a document shows a **Download** link next to a file field. The file is sent as a download and is never shown in the page, whatever its type. The link goes through the same checks as the page itself: the role.
