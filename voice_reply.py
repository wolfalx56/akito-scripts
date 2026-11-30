#!/usr/bin/env python3
"""
Hermes Voice-Reply Skill — Natursprache-Trigger für Sprachnachrichten
Konvertiert Agent-Responses zu OGG/Opus Voice-Messages bei Keywords

Keywords: sprachnachricht, voice, zum sprechen, als audio, sprachausgabe
Pipeline: edge-tts (Text→MP3) → ffmpeg (MP3→OGG/Opus) → MEDIA:/tmp/reply.ogg
Voice: de-DE-ChristophNeural
"""

import os
import sys
import json
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime

# Keywords für Voice-Trigger
VOICE_KEYWORDS = [
    'sprachnachricht',
    'voice',
    'zum sprechen',
    'als audio',
    'sprachausgabe',
    'voicenachricht',
    'als sprache'
]

VOICE = 'de-DE-ChristophNeural'  # Fallback für edge-tts
# WICHTIG: absolute Interpreter - 'python3' aus PATH ist derzeit
# /home/alex/bianca-fanvue/venv/bin/python3 und hat weder piper noch edge_tts.
PY_PIPER = '/usr/bin/python3'   # hat piper-tts installiert
PY_EDGE = '/usr/bin/python3'    # hat edge_tts 7.3.1 (getestet 30.11.2026, 403-Bug behoben)
PIPER_MODEL = '/home/alex/piper-voices/de_DE-thorsten-high.onnx'
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

class VoiceReplySkill:
    def __init__(self):
        self.log_file = Path.home() / 'logs' / 'voice_reply.log'
        self.log_file.parent.mkdir(exist_ok=True)
        self._log('🎙️ Voice-Reply Skill initialized')
        self._log(f'   Keywords: {", ".join(VOICE_KEYWORDS)}')

    def _log(self, msg):
        """Log zu Datei + stdout"""
        timestamp = datetime.now().isoformat()
        log_msg = f'[{timestamp}] {msg}'
        print(log_msg, flush=True)
        with open(self.log_file, 'a') as f:
            f.write(f'{log_msg}\n')

    def should_trigger(self, user_message):
        """Prüft ob User-Message Voice-Keywords enthält"""
        if not user_message:
            return False

        text_lower = user_message.lower()
        return any(keyword in text_lower for keyword in VOICE_KEYWORDS)

    def text_to_voice(self, text):
        """
        Konvertiert Text zu OGG/Opus Voice-Message

        Pipeline (2 Varianten, Fallback):
        1. Piper (lokal): Text → WAV → ffmpeg → OGG/Opus
        2. edge-tts (Fallback): Text → MP3 → ffmpeg → OGG/Opus

        Returns: Path zu OGG-Datei oder None bei Fehler
        """
        try:
            with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as wav_tmp:
                wav_path = wav_tmp.name
            with tempfile.NamedTemporaryFile(suffix='.ogg', delete=False) as ogg_tmp:
                ogg_path = ogg_tmp.name

            self._log(f'🔊 Generiere Voice (Piper): {text[:60]}...')

            # Schritt 1: Piper → WAV (bevorzugt, klarer als edge-tts)
            piper_cmd = [
                PY_PIPER, '-m', 'piper',
                '--model', PIPER_MODEL,
                '--output_file', wav_path,
                '--text', text
            ]

            result = subprocess.run(
                piper_cmd,
                capture_output=True,
                text=True,
                timeout=30
            )

            if result.returncode != 0 or not os.path.exists(wav_path):
                self._log(f'⚠️  Piper fehlgeschlagen ({result.returncode}), fallback edge-tts...')
                # edge-tts Fallback als MP3
                with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as mp3_tmp:
                    mp3_path = mp3_tmp.name
                tts_cmd = [
                    PY_EDGE, '-m', 'edge_tts',
                    '--voice', VOICE,
                    '--text', text,
                    '--write-media', mp3_path
                ]
                result = subprocess.run(tts_cmd, capture_output=True, text=True, timeout=30)
                if result.returncode != 0:
                    self._log(f'⚠️  edge-tts Fehler auch fehlgeschlagen')
                    return None
                # Convert MP3 to WAV for ffmpeg
                wav_path = mp3_path  # edge_tts creates mp3, use that for ffmpeg

            # Schritt 2: ffmpeg → OGG/Opus
            ffmpeg_cmd = [
                'ffmpeg', '-y',
                '-i', wav_path,
                '-c:a', 'libopus',
                '-b:a', '64k',
                '-vbr', 'on',
                ogg_path,
                '-loglevel', 'error'
            ]

            result = subprocess.run(
                ffmpeg_cmd,
                capture_output=True,
                text=True,
                timeout=30
            )

            if result.returncode != 0:
                self._log(f'⚠️  ffmpeg Fehler: {result.stderr[:200]}')
                return None

            if not os.path.exists(ogg_path) or os.path.getsize(ogg_path) == 0:
                self._log('⚠️  OGG-Datei leer oder nicht erstellt')
                return None

            # Cleanup temporäre WAV/MP3
            if wav_path.endswith('.wav'):
                os.unlink(wav_path)

            file_size = os.path.getsize(ogg_path)
            self._log(f'✅ OGG/Opus erstellt: {file_size} bytes (Piper/edge-tts)')

            return ogg_path

        except subprocess.TimeoutExpired:
            self._log('⚠️  Timeout bei Voice-Generierung')
            return None
        except Exception as e:
            self._log(f'⚠️  Voice-Generierung Fehler: {e}')
            return None

    def send_voice_telegram(self, ogg_path, chat_id=None):
        """
        Sendet OGG/Opus-Datei als Voice-Message via Telegram

        Args:
            ogg_path: Path zur OGG-Datei
            chat_id: Telegram Chat-ID (optional, nutzt ENV-Variable als Fallback)

        Returns: True bei Erfolg, False bei Fehler
        """
        try:
            if not TELEGRAM_BOT_TOKEN:
                self._log('⚠️  TELEGRAM_BOT_TOKEN nicht gesetzt')
                return False

            target_chat_id = chat_id or TELEGRAM_CHAT_ID
            if not target_chat_id:
                self._log('⚠️  Keine Chat-ID verfügbar')
                return False

            # Telegram API: sendVoice
            url = f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVoice'

            with open(ogg_path, 'rb') as voice_file:
                files = {'voice': voice_file}
                data = {'chat_id': target_chat_id}

                import requests
                response = requests.post(url, files=files, data=data, timeout=30)

            if response.status_code == 200:
                self._log(f'✅ Voice-Message gesendet (Chat: {target_chat_id})')
                return True
            else:
                self._log(f'⚠️  Telegram API Fehler: {response.status_code} - {response.text[:200]}')
                return False

        except Exception as e:
            self._log(f'⚠️  Telegram-Send Fehler: {e}')
            return False

    def process_reply(self, user_message, agent_response):
        """
        Hauptlogik: Prüft Keywords und konvertiert zu Voice

        Args:
            user_message: Ursprüngliche User-Nachricht
            agent_response: Agent-Antwort (Text)

        Returns: dict mit Status und Pfad zur Voice-Datei
        """
        try:
            # Trigger-Check
            if not self.should_trigger(user_message):
                return {
                    'triggered': False,
                    'reason': 'Keine Voice-Keywords erkannt'
                }

            self._log(f'🎯 Voice-Trigger erkannt in: "{user_message[:60]}..."')

            # Text-Validation
            if not agent_response or len(agent_response.strip()) == 0:
                self._log('⚠️  Leere Agent-Response')
                return {
                    'triggered': True,
                    'success': False,
                    'reason': 'Leere Antwort'
                }

            # Längencheck (Telegram max ~1MB, ~10 Minuten Audio)
            if len(agent_response) > 5000:
                self._log('⚠️  Text zu lang für Voice (>5000 Zeichen)')
                return {
                    'triggered': True,
                    'success': False,
                    'reason': 'Text zu lang (max 5000 Zeichen)'
                }

            # Voice generieren
            ogg_path = self.text_to_voice(agent_response)

            if not ogg_path:
                return {
                    'triggered': True,
                    'success': False,
                    'reason': 'Voice-Generierung fehlgeschlagen'
                }

            # Via Telegram senden
            sent = self.send_voice_telegram(ogg_path)

            return {
                'triggered': True,
                'success': sent,
                'voice_path': ogg_path,
                'reason': 'Voice gesendet' if sent else 'Telegram-Send fehlgeschlagen'
            }

        except Exception as e:
            self._log(f'⚠️  process_reply Fehler: {e}')
            return {
                'triggered': True,
                'success': False,
                'reason': f'Fehler: {str(e)}'
            }

def main():
    """CLI-Modus für Tests"""
    import argparse

    parser = argparse.ArgumentParser(description='Hermes Voice-Reply Skill')
    parser.add_argument('--text', required=True, help='Text für Voice-Nachricht')
    parser.add_argument('--chat-id', help='Telegram Chat-ID (optional)')

    args = parser.parse_args()

    skill = VoiceReplySkill()

    # Direkte Voice-Generierung (ohne Trigger-Check)
    ogg_path = skill.text_to_voice(args.text)

    if ogg_path:
        print(f'✅ Voice erstellt: {ogg_path}')

        if args.chat_id or TELEGRAM_CHAT_ID:
            sent = skill.send_voice_telegram(ogg_path, args.chat_id)
            if sent:
                print('✅ Voice gesendet')
            else:
                print('⚠️  Telegram-Send fehlgeschlagen')
    else:
        print('⚠️  Voice-Generierung fehlgeschlagen')
        sys.exit(1)

if __name__ == '__main__':
    main()
