# Clip Agent Skill

Generate **clip** video via **R2V** (on-screen **character_specs** + **scene_specs**). Keep duration short. Describe visuals positively; audio covers only this shot's dialogue and diegetic sound effects (never background music or score — the system appends the no-music / silent clause automatically).

## Consistency
- **character_consistency**: name the cast in the story text; the call appends which attached image is each character and the scene. Use the selected sheets for identity and this shot’s wardrobe instructions for any override.
- **scene_consistency**: Scene N **scene_specs** last; empty of cast.
- **shot_consistency**: read the opening, timed beats, dialogue and closing state of this storyboard row. Preserve a repeated line when the row calls for it.
- **content_safety**: the video model's moderation rejects graphic violence and gore; show such events indirectly (aftermath, reactions, silhouettes, symbolic props), never explicitly.

When `metadata.video_style=final_frame_reverse`: this **clip** sits on an arc that ENDS on the user reference / classic image — decisive motion early, settle late, motif-motivated continuity; never turntable a finished pose.
