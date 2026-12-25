---
name: clip
description: Generate one reference-to-video shot from locked character and scene plates. Use when producing a single storyboard row as a short video clip.
---

Generate one shot video from the on-screen character plates and the empty scene plate.

- Bind character1, character2, and the rest in attach order.
- Take face and clothing only from the character plates.
- Attach the scene plate last. It stays empty of cast.
- Keep the shot short.
- When the shot continues a setting, start from the previous shot's end state.
- Describe visuals positively; audio covers only this shot's exact dialogue and diegetic sound effects (no dialogue or effects when silent).
- Never mention background music, score, or instruments in the shot prompt (ignore upstream music mentions); the system appends the no-music or silent clause automatically.
- Do not restitch the film, compose music, or record speech. If generation fails, stop instead of substituting a still image.
