/** Native-frame probes for existing adapter fixtures, outside production contracts. */
export function inspectProtocol(protocol) {
  const model = protocol.model;
  const methods = ['handshake', 'playback', 'rejectUnsupportedImage', 'waitForReady',
    'readyAck', 'connectionInfo', 'pauseVideo', 'resumeVideo', 'mediaSnapshot',
    'response', 'cancel', 'context', 'resetMedia'];
  for (const name of methods) protocol[name] = (...args) => model[name](...args);
  protocol.session = (options,modelName,ready) => model.session(protocol.prepareSession(options),modelName,ready);
  protocol.sendNotice = (context,speech,reply=true) => protocol.sendContext({context,reply:reply?{kind:'answer',speech}:undefined});
  protocol.normalize = (event, responseId) => model.normalizeEvents(event, responseId);
  protocol.audio = (...args) => model.audioPcm(...args);
  protocol.video = frame => model.videoInput(frame);
  protocol.text = (...args) => model.textEvents(...args);
  protocol.toolOutput = (callId, output) => model.toolOutput(callId, JSON.stringify(output));
  protocol.toolAvailable = (name, tools) => !tools || tools.some(tool => (tool.function?.name || tool.name) === name);
  protocol.toolResult = (callId, brief, context, language, includeOutput) => model.resultPackets({
    callId, outputMode:includeOutput?'include':'omit', speech:brief.summary, context:JSON.stringify({brief,context,language}),
    output:JSON.stringify({...brief,task_context:context}),
  });
  for (const [name, key] of Object.entries({supportsTextInput:'text', supportsImageInput:'image'})) {
    Object.defineProperty(protocol,name,{get:()=>protocol.policy.input[key]});
  }
  Object.defineProperty(protocol,'decodeAudio',{configurable:true,
    get:()=>model.decodeAudio.bind(model), set:value=>{model.decodeAudio=value;},
  });
  return protocol;
}

export function sessionProbe(Session) {
  return class extends Session {
    constructor(...args) { super(...args); inspectProtocol(this.protocol); }
    handleEvent(event) {
      if (event.kind) return super.handleEvent(event);
      this.protocol.model.observeEvent(event);
      const result=this.protocol.model.receiveResult(event);
      const unified=result && this.protocol.sessionEvent(result,this.config.tools);
      if (unified) return super.handleEvent(unified);
    }
    forwardFunctionCall(call,parameters=call.parameters || JSON.parse(call.arguments)) {
      const { arguments: _arguments, ...identity } = call;
      return super.forwardFunctionCall({...identity, parameters});
    }
    enqueueAudioDelta(event,responseId) {
      const output=event.pcm ? event : this.protocol.model.describeResult({type:'response.audio.delta',...event}).output;
      return super.enqueueAudioDelta(output,responseId);
    }
  };
}

