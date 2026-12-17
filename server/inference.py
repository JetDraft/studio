"""Transport for the studio's common conversation and tool-call format."""
import json
import re
from uuid import UUID, uuid5

from .model_catalog import connection_ready, provider_connection


def provider_for(settings, profile, *, image=False):
    if not profile:
        return None
    connection = provider_connection(settings.get('_studio', {}), profile['providerId'], profile.get('credentialProviderId'))
    if not connection or not connection.get('enabled') or connection['adapter'] != profile['adapter']:
        raise ValueError('Сохранённый провайдер недоступен. Откройте настройки студии.')
    current_url = (connection.get('imageBaseUrl') or connection['baseUrl']) if image else connection['baseUrl']
    if profile['endpoint'] != current_url:
        raise ValueError('Адрес сохранённого подключения изменился. Подготовьте новое задание.')
    if connection['adapter'] not in ('comfyui', 'local') and not connection_ready(connection):
        raise ValueError('Подключите выбранного провайдера в настройках студии.')
    return connection


def image_part(url, anthropic=False):
    if not anthropic:
        return dict(type='image_url', image_url={'url': url})
    if match := re.fullmatch(r'data:(image/[a-z]+);base64,(.+)', url):
        source = dict(type='base64', media_type=match[1], data=match[2])
    elif url.startswith('https://'):
        source = dict(type='url', url=url)
    else:
        raise ValueError('Провайдеру нужен подготовленный JPEG, PNG или WebP.')
    return dict(type='image', source=source)


def content_parts(content, anthropic=False):
    if isinstance(content, str):
        return [dict(type='text', text=content)] if content else []
    return [image_part(part['image_url'], anthropic) if part['type'] == 'input_image'
            else dict(type='text', text=part.get('text') or part.get('refusal') or '')
            for part in content or [] if part.get('type') in ('input_image', 'input_text', 'output_text', 'refusal', 'text')]


def anthropic_messages(items):
    messages = []

    def append(role, blocks):
        if not blocks:
            return
        if messages and messages[-1]['role'] == role:
            messages[-1]['content'].extend(blocks)
        else:
            messages.append(dict(role=role, content=blocks))

    for item in items:
        kind = item.get('type')
        if kind == 'function_call':
            append('assistant', [dict(type='tool_use', id=item['call_id'], name=item['name'], input=json.loads(item['arguments']))])
        elif kind == 'function_call_output':
            append('user', [dict(type='tool_result', tool_use_id=item['call_id'], content=item['output'])])
        elif item.get('role') in ('user', 'assistant'):
            append(item['role'], content_parts(item.get('content'), True))
    return messages


def chat_messages(instructions, items):
    messages = [dict(role='system', content=instructions)] if instructions else []
    for item in items:
        kind = item.get('type')
        if kind == 'function_call':
            if not messages or messages[-1]['role'] != 'assistant':
                messages.append(dict(role='assistant', content=None))
            messages[-1].setdefault('tool_calls', []).append(dict(type='function', id=item['call_id'],
                function=dict(name=item['name'], arguments=item['arguments'])))
        elif kind == 'function_call_output':
            messages.append(dict(role='tool', tool_call_id=item['call_id'], content=item['output']))
        elif item.get('role') in ('user', 'assistant'):
            content = content_parts(item.get('content'))
            if content:
                text = '\n\n'.join(part['text'] for part in content) if all(part['type'] == 'text' for part in content) else content
                messages.append(dict(role=item['role'], content=text))
    return messages


def response_text(text):
    return dict(type='message', role='assistant', content=[dict(type='output_text', text=text)])


def response_call(id_, name, arguments):
    return dict(type='function_call', call_id=id_, id=id_, name=name, arguments=arguments)


def respond(request, connection, profile, body, *, check=None, on_event=None):
    adapter = connection['adapter']
    base = profile['endpoint'].rstrip('/')
    key = connection.get('key')
    headers = {'Authorization': 'Bearer ' + key} if key else {}
    params = profile['params']
    if not params.get('vision', True) and any(part.get('type') == 'input_image' for item in body['input']
                                              if isinstance(item.get('content'), list) for part in item['content']):
        raise ValueError('У выбранной модели выключен анализ изображений. Выберите модель с поддержкой фото.')
    def send(route, payload):
        options = dict(timeout=180)
        if check:
            options.update(timeout=360, check=check)
        if on_event:
            payload = dict(payload, stream=True)
            options['on_event'] = on_event
        reply = request('POST', base + route, headers=headers, json=payload, **options)
        return reply if isinstance(reply, dict) else reply.json()

    if adapter in ('openai', 'openrouter'):
        return send('/responses', body)

    tools = body.get('tools', [])
    mode = body.get('tool_choice', 'auto')
    if adapter == 'anthropic':
        headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}
        payload = dict(model=profile['nativeId'], max_tokens=body['max_output_tokens'], system=body['instructions'],
                       messages=anthropic_messages(body['input']))
        if tools:
            payload['tools'] = [dict(name=tool['name'], description=tool.get('description', ''),
                                     input_schema=tool['parameters']) for tool in tools]
            payload['tool_choice'] = {'type': mode}
        if 'temperature' in params:
            payload['temperature'] = min(params['temperature'], 1)
        reply = send('/messages', payload)
        output = []
        for part in reply.get('content', []):
            if part['type'] == 'tool_use':
                output.append(response_call(part['id'], part['name'], json.dumps(part['input'], ensure_ascii=False)))
            elif part['type'] == 'text':
                output.append(response_text(part['text']))
        incomplete = reply.get('stop_reason') in ('max_tokens', 'model_context_window_exceeded', 'pause_turn')
    elif adapter == 'openai-chat':
        payload = dict(model=profile['nativeId'], messages=chat_messages(body['instructions'], body['input']),
                       max_tokens=body['max_output_tokens'])
        if tools:
            payload['tools'] = [dict(type='function', function={name: tool[name] for name in ('name', 'description', 'parameters')})
                                for tool in tools]
            payload['tool_choice'] = mode
        if 'temperature' in params:
            payload['temperature'] = params['temperature']
        reply = send('/chat/completions', payload)
        choices = reply.get('choices') or []
        if not choices:
            raise ValueError('Сервер вернул ответ без вариантов.')
        message = choices[0]['message']
        output = [response_text(message['content'])] if message.get('content') else []
        for item in message.get('tool_calls') or []:
            call = item['function']
            arguments = call['arguments']
            output.append(response_call(item['id'], call['name'], arguments if isinstance(arguments, str) else json.dumps(arguments)))
        incomplete = choices[0].get('finish_reason') in ('length', 'content_filter')
    else:
        raise ValueError('Этот протокол не поддерживает текстовый ответ.')
    return dict(output=output, status='incomplete' if incomplete else 'completed')


def step_model(context, role, old_model):
    profile = (context.state().get('inferenceProfiles') or {}).get(role)
    if not profile:
        return old_model
    context.patch(dict(stepProfile=profile, stepProviderId=profile['providerId']))
    return profile['nativeId']


def scoped_credentials(settings, profile):
    if not profile:
        return settings
    connection = provider_for(settings, profile)
    return settings | {profile['adapter'] + 'Key': connection.get('key')}


def director_call(engine, row, context, task, step, fallback, endpoint, body):
    state = context.state()
    profile = (state.get('inferenceProfiles') or {}).get(task)
    if not profile:
        return fallback(engine, row, context, step, endpoint, body)
    if profile['adapter'] == 'fal':
        model = step_model(context, task, body['model'] if body else '')
        if body:
            body = dict(body, model=model, max_tokens=min(body['max_tokens'], profile['params']['maxTokens']))
        return fallback(engine, row, context, step, profile['params'].get('route', endpoint), body)

    if (saved := state.get('directorReply')) and saved['step'] == step:
        return {'output': saved['output']}
    if not body:
        raise ValueError('Для повтора разбора нужны исходные данные. Подготовьте новое задание.')
    connector = provider_for(engine.vault.read(row['owner']), profile)
    step_id = str(uuid5(UUID(row['id']), step))
    context.patch(dict(stepProfile=profile, stepProviderId=profile['providerId'], stepRequestId=step_id, provider=profile['adapter']))
    inputs = [dict(type='input_text', text=body['prompt'])]
    inputs.extend(dict(type='input_image', image_url=image) for image in body.get('image_urls', []))
    payload = dict(model=profile['nativeId'], instructions=body['system_prompt'], store=False,
                   input=[dict(role='user', content=inputs)], tools=[], tool_choice='none',
                   max_output_tokens=min(body['max_tokens'], profile['params']['maxTokens']))

    def paid(method, url, *, headers, json, timeout):
        return engine.paid(dict(row, id=step_id), context, method, url, headers=headers, json=json)

    reply = respond(paid, connector, profile, payload)
    context.check()
    text = '\n'.join(part.get('text', '') for item in reply.get('output', []) if item['type'] == 'message'
                     for part in item.get('content', []) if part.get('type') == 'output_text').strip()
    if not text or reply.get('status') != 'completed':
        context.patch(dict(providerTerminalError=True, submissionState='completed'))
        raise ValueError('Модель не завершила разбор. Проверьте лимит ответа.')
    context.patch(dict(directorReply=dict(step=step, output=text), submissionState='completed'))
    return {'output': text}
