"""Register chat speech independently of the full-duplex provider plugin."""

from agent_gateway.extensions.sdk import ApplicationPluginExtension


class SpeechExtension(ApplicationPluginExtension):
    plugin_id = "speech"

    async def initialize(self, config):
        pass

    async def shutdown(self):
        pass

    def bind_web_channel(self, channel, services):
        from jiuwenswarm.gateway.channel_manager.web.speech_handlers import register_speech_handlers

        register_speech_handlers(channel)


async def register_extensions(registry):
    extension = SpeechExtension()
    registry.register_application_plugin(extension)
    return [extension]
