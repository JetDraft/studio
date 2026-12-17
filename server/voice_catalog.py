"""Supported native casting voices, from platform.minimax.io/docs/faq/system-voice-id."""

SPEECH_MODEL = 'fal-ai/minimax/speech-2.8-turbo'
RUNWARE_SPEECH_MODEL = 'minimax:speech@2.8'
MINIMAX_SPEECH_MODELS = (SPEECH_MODEL, RUNWARE_SPEECH_MODEL)
ELEVEN_SPEECH_MODEL = 'fal-ai/elevenlabs/tts/multilingual-v2'
RUNPOD_MINIMAX_MODEL = 'runpod/minimax-speech-02-hd'
RUNPOD_CHATTERBOX_MODEL = 'runpod/chatterbox-turbo'
RUNPOD_QWEN_MODEL = 'runpod/qwen3-tts-voicedesign'
RUNPOD_ESPEECH_MODEL = 'runpod/espeech-tts-1-rl-v2'
RUNPOD_ESPEECH_PROVIDER = 'runpod-espeech'
ESPEECH_REFERENCE_ROLE = 'russian-voice-reference'
ESPEECH_TEXT_LIMIT = 300
ESPEECH_REFERENCE_MAX_SECONDS = 15
RUNPOD_SPEECH_MODELS = {
    RUNPOD_MINIMAX_MODEL: 'runpod-minimax-speech',
    RUNPOD_CHATTERBOX_MODEL: 'runpod-chatterbox-turbo',
    RUNPOD_QWEN_MODEL: 'runpod-qwen3-voicedesign',
}
EMOTIVE_SPEECH_MODELS = (SPEECH_MODEL, RUNPOD_MINIMAX_MODEL, RUNPOD_QWEN_MODEL)
REFERENCE_SPEECH_MODEL = 'fal-ai/chatterbox/text-to-speech/multilingual'
RUNWARE_REFERENCE_MODEL = 'alibaba:qwen@3-tts-1.7b-base'
SPEECH_MODELS = {
    SPEECH_MODEL: ('MiniMax Speech 2.8 Turbo', .06),
    RUNWARE_SPEECH_MODEL: ('MiniMax Speech 2.8 Turbo', .06),
    ELEVEN_SPEECH_MODEL: ('ElevenLabs Multilingual v2', .10),
    RUNPOD_MINIMAX_MODEL: ('MiniMax Speech 02 HD', .05),
    RUNPOD_CHATTERBOX_MODEL: ('Chatterbox Turbo', None),
    RUNPOD_QWEN_MODEL: ('Qwen3 VoiceDesign', None),
}


def speech_provider(model):
    if model in RUNPOD_SPEECH_MODELS:
        return 'runpod'
    return 'runware' if model == RUNWARE_SPEECH_MODEL else 'fal'
ELEVEN_LANGUAGES = frozenset(('en', 'ru', 'ja', 'es', 'de', 'fr', 'it', 'pt', 'zh', 'ko', 'uk', 'pl', 'nl',
                              'ar', 'tr', 'id', 'ro', 'el', 'cs', 'fi', 'hi'))
VOICE_DESIGN_LANGUAGES = frozenset(('zh', 'en', 'ja', 'ko', 'de', 'fr', 'ru', 'pt', 'es', 'it'))
SPEECH_LANGUAGES = {ELEVEN_SPEECH_MODEL: ELEVEN_LANGUAGES, RUNPOD_CHATTERBOX_MODEL: frozenset(('en',)),
                    RUNPOD_QWEN_MODEL: VOICE_DESIGN_LANGUAGES}
EMOTIONS = ('neutral', 'happy', 'sad', 'angry', 'fearful', 'disgusted', 'surprised')
REFERENCE_TEXT_LIMIT = 300
VOICE_SAMPLE_TEXT_LIMIT = 300
VOICE_SAMPLE_DESCRIPTION_LIMIT = 1200
RUNWARE_VOICE_DESCRIPTION_LIMIT = 500
RUNWARE_VOICE_DESCRIPTION_REJECTION = f'Instructions too long (max {RUNWARE_VOICE_DESCRIPTION_LIMIT} characters)'
RUNWARE_VOICE_DESCRIPTION_ERROR = f'Сократите описание голоса до {RUNWARE_VOICE_DESCRIPTION_LIMIT} символов для Runware.'
VOICE_DESIGN_MODELS = {
    'runware': ('alibaba:qwen@3-tts-1.7b-voicedesign', .015),
    'fal': ('fal-ai/qwen-3-tts/voice-design/1.7b', .09),
}

VOICE_AGES = {
    'Russian_HandsomeChildhoodFriend': 'young',
    'Russian_BrightHeroine': 'young',
    'Russian_AmbitiousWoman': 'adult',
    'Russian_ReliableMan': 'adult',
    'Russian_CrazyQueen': 'adult',
    'Russian_PessimisticGirl': 'young',
    'Russian_AttractiveGuy': 'young',
    'Russian_Bad-temperedBoy': 'teen',
    'English_CalmWoman': 'adult',
    'English_Trustworth_Man': 'adult',
    'English_Gentle-voiced_man': 'adult',
    'English_radiant_girl': 'young',
    'Japanese_OptimisticYouth': 'young',
    'Japanese_IntellectualSenior': 'older',
    'Spanish_SereneWoman': 'adult',
    'Spanish_ReservedYoungMan': 'young',
    'Chinese (Mandarin)_Mature_Woman': 'adult',
    'Chinese (Mandarin)_Gentle_Youth': 'young',
    'Korean_BraveYouth': 'young',
    'Indonesian_ReservedYoungMan': 'young',
}
REFERENCE_LANGUAGES = frozenset(('en','ar','da','de','el','es','fi','fr','he','hi','it','ja','ko','ms','nl','no',
                                 'pl','pt','ru','sv','sw','tr','zh'))
VOICES = {
    'en': ('English', (
        'English_CalmWoman', 'English_Trustworth_Man', 'English_expressive_narrator', 'English_Gentle-voiced_man', 'English_radiant_girl',
    )),
    'ru': ('Russian', (
        'Russian_HandsomeChildhoodFriend', 'Russian_BrightHeroine', 'Russian_AmbitiousWoman', 'Russian_ReliableMan', 'Russian_CrazyQueen', 'Russian_PessimisticGirl',
        'Russian_AttractiveGuy', 'Russian_Bad-temperedBoy',
    )),
    'ja': ('Japanese', (
        'Japanese_KindLady', 'Japanese_GentleButler', 'Japanese_DecisivePrincess', 'Japanese_OptimisticYouth', 'Japanese_IntellectualSenior',
    )),
    'es': ('Spanish', (
        'Spanish_SereneWoman', 'Spanish_ReservedYoungMan', 'Spanish_WiseScholar', 'Spanish_Kind-heartedGirl', 'Spanish_Narrator',
    )),
    'de': ('German', (
        'German_FriendlyMan', 'German_SweetLady', 'German_PlayfulMan',
    )),
    'fr': ('French', (
        'French_Male_Speech_New', 'French_Female_News Anchor', 'French_CasualMan', 'French_MovieLeadFemale', 'French_FemaleAnchor', 'French_MaleNarrator',
    )),
    'it': ('Italian', (
        'Italian_BraveHeroine', 'Italian_Narrator', 'Italian_WanderingSorcerer', 'Italian_DiligentLeader',
    )),
    'pt': ('Portuguese', (
        'Portuguese_ConfidentWoman', 'Portuguese_Deep-VoicedGentleman', 'Portuguese_Strong-WilledBoy', 'Portuguese_SentimentalLady',
    )),
    'zh': ('Chinese', (
        'Chinese (Mandarin)_Gentleman', 'Chinese (Mandarin)_Mature_Woman', 'Chinese (Mandarin)_Gentle_Youth', 'Chinese (Mandarin)_Warm_Girl',
    )),
    'yue': ('Chinese,Yue', (
        'Cantonese_GentleLady', 'Cantonese_PlayfulMan', 'Cantonese_CuteGirl',
    )),
    'ko': ('Korean', (
        'Korean_CalmGentleman', 'Korean_CalmLady', 'Korean_BraveYouth', 'Korean_AthleticGirl',
    )),
    'uk': ('Ukrainian', (
        'Ukrainian_CalmWoman', 'Ukrainian_WiseScholar',
    )),
    'pl': ('Polish', (
        'Polish_male_1_sample4', 'Polish_male_2_sample3', 'Polish_female_1_sample1', 'Polish_female_2_sample3',
    )),
    'nl': ('Dutch', (
        'Dutch_kindhearted_girl', 'Dutch_bossy_leader',
    )),
    'ar': ('Arabic', (
        'Arabic_CalmWoman', 'Arabic_FriendlyGuy',
    )),
    'tr': ('Turkish', (
        'Turkish_CalmWoman', 'Turkish_Trustworthyman',
    )),
    'id': ('Indonesian', (
        'Indonesian_SweetGirl', 'Indonesian_ReservedYoungMan', 'Indonesian_CharmingGirl', 'Indonesian_CalmWoman', 'Indonesian_ConfidentWoman', 'Indonesian_CaringMan',
    )),
    'th': ('Thai', (
        'Thai_male_1_sample8', 'Thai_male_2_sample2', 'Thai_female_1_sample1', 'Thai_female_2_sample2',
    )),
    'vi': ('Vietnamese', (
        'Vietnamese_kindhearted_girl',
    )),
    'ro': ('Romanian', (
        'Romanian_male_1_sample2', 'Romanian_male_2_sample1', 'Romanian_female_1_sample4', 'Romanian_female_2_sample1',
    )),
    'el': ('Greek', (
        'greek_male_1a_v1', 'Greek_female_1_sample1', 'Greek_female_2_sample3',
    )),
    'cs': ('Czech', (
        'czech_male_1_v1', 'czech_female_5_v7', 'czech_female_2_v2',
    )),
    'fi': ('Finnish', (
        'finnish_male_3_v1', 'finnish_male_1_v2', 'finnish_female_4_v1',
    )),
    'hi': ('Hindi', (
        'hindi_male_1_v2', 'hindi_female_2_v1', 'hindi_female_1_v2',
    )),
}

# IDs with an identified voice type in the provider catalog. Ambiguous presets stay unclassified.
VOICE_GENDERS = {
    **dict.fromkeys((
        'English_CalmWoman', 'English_radiant_girl',
        'Russian_BrightHeroine', 'Russian_AmbitiousWoman', 'Russian_CrazyQueen', 'Russian_PessimisticGirl',
        'Japanese_KindLady', 'Japanese_DecisivePrincess', 'Spanish_SereneWoman', 'Spanish_Kind-heartedGirl',
        'German_SweetLady', 'French_Female_News Anchor', 'French_MovieLeadFemale', 'French_FemaleAnchor',
        'Italian_BraveHeroine', 'Portuguese_ConfidentWoman', 'Portuguese_SentimentalLady',
        'Chinese (Mandarin)_Mature_Woman', 'Chinese (Mandarin)_Warm_Girl', 'Cantonese_GentleLady', 'Cantonese_CuteGirl',
        'Korean_CalmLady', 'Korean_AthleticGirl', 'Ukrainian_CalmWoman',
        'Polish_female_1_sample1', 'Polish_female_2_sample3', 'Dutch_kindhearted_girl', 'Arabic_CalmWoman',
        'Turkish_CalmWoman', 'Indonesian_SweetGirl', 'Indonesian_CharmingGirl', 'Indonesian_CalmWoman',
        'Indonesian_ConfidentWoman', 'Thai_female_1_sample1', 'Thai_female_2_sample2', 'Vietnamese_kindhearted_girl',
        'Romanian_female_1_sample4', 'Romanian_female_2_sample1', 'Greek_female_1_sample1', 'Greek_female_2_sample3',
        'czech_female_5_v7', 'czech_female_2_v2', 'finnish_female_4_v1', 'hindi_female_1_v2', 'hindi_female_2_v1',
    ), 'female'),
    **dict.fromkeys((
        'English_Trustworth_Man', 'English_Gentle-voiced_man',
        'Russian_HandsomeChildhoodFriend', 'Russian_ReliableMan', 'Russian_AttractiveGuy', 'Russian_Bad-temperedBoy',
        'Japanese_GentleButler', 'Spanish_ReservedYoungMan', 'German_FriendlyMan', 'German_PlayfulMan',
        'French_Male_Speech_New', 'French_CasualMan', 'French_MaleNarrator',
        'Portuguese_Deep-VoicedGentleman', 'Portuguese_Strong-WilledBoy', 'Chinese (Mandarin)_Gentleman',
        'Cantonese_PlayfulMan', 'Korean_CalmGentleman', 'Polish_male_1_sample4', 'Polish_male_2_sample3',
        'Arabic_FriendlyGuy', 'Turkish_Trustworthyman', 'Indonesian_ReservedYoungMan', 'Indonesian_CaringMan',
        'Thai_male_1_sample8', 'Thai_male_2_sample2', 'Romanian_male_1_sample2', 'Romanian_male_2_sample1',
        'greek_male_1a_v1', 'czech_male_1_v1', 'finnish_male_1_v2', 'finnish_male_3_v1', 'hindi_male_1_v2',
    ), 'male'),
}
