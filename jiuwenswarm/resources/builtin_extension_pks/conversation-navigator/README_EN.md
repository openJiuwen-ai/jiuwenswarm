# Conversation Navigator Plugin

### When it is active

A built-in in-page WebUI plugin. It is installed automatically the first time the app starts and is on by
default; open **Extensions → My Extensions → Plugins** to view its details or switch it off, which also
removes the navigation from the conversation. Restart the app completely to pick up a changed copy. It is available only on the chat page of the
personal edition outside `auto_harness` mode: the enterprise edition does not load WebUI plugins, and
`auto_harness` mode does not open plugin tabs in the right workspace.

### How to use it

1. Open a conversation with at least two questions. A vertical rail of tick marks appears by itself over the
   right-hand middle of the conversation, one tick per question; there is no button to click. The rail sits
   on top of the messages without narrowing the conversation, and the tick of the question you are reading
   is longer.
2. Move the mouse over the rail (or Tab to a tick) and the list of questions grows out of the ticks: each
   row is the preview of one question and ends with its dash, so the dashes simply become part of the
   list. The dash of the question you are reading is the longest, the dash of the row under the mouse is
   a little shorter, and the others are shortest. Type in the search box to show only the matching
   questions. Move the mouse away and the list collapses back to the ticks.
3. Click a question in the list, or a tick directly, and the chat timeline scrolls to that message and
   highlights it briefly. When the question is in older history that has not been shown yet, the history is
   published up to that batch first.
4. The list keeps the height of about ten questions; with more questions, scroll inside the list with the
   mouse wheel. New questions are appended automatically. After you switch to another conversation the list
   shows only that conversation's questions, and the search term of the previous one is not kept.

With a very large number of questions the list shows 300 questions per page, starting with the newest page;
click **Show earlier questions** at the top to go to an earlier page, and **Show newer questions** at the
bottom to come back. The ticks move closer together as questions accumulate, so the rail keeps roughly the
same height.

### What is listed

Only real user questions are listed. Slash-command output, automatic heartbeat turns, background requests
from other conversations, results delivered by tools or sub-agents, and records used only to restore task
progress are left out. Input that supplements a running task is kept and carries a **Supplement** marker.

### Host capabilities it relies on

The plugin works only through in-page host capabilities and reads no internal application state:

- `ops.conversation.queries()` reads every question loaded for the current conversation.
- `ops.conversation.reveal(key)` asks the host to bring the timeline to a question.
- The `conversation.queries` session event is sent by the host when the questions of the conversation
  change, and the plugin reads the list again.

Where these capabilities are not provided (for example in the group chat workspace), the panel shows
**Conversation navigation is not available here** and nothing else is affected. The list covers only the
history already loaded in the page; history that is still loading in the background is added later.
