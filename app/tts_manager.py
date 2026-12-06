import os
import logging
import asyncio
from typing import List, Optional, Callable, Dict, Any
from app.tts_errors import record_tts_error

logger = logging.getLogger(__name__)

class TTSManager:
    """
    Centralized manager for TTS (Text-to-Speech) requests with automatic fallback
    across multiple providers and voices on failures like 'NoAudioReceived'.
    """
    def __init__(self, providers: Optional[List[Dict[str, Any]]] = None):
        # Default providers configuration if none given
        # Each provider can be a dict with: 'name', 'func' (async callable), and optional default kwargs
        self.providers = providers or []

    async def synthesize(self, text: str, output_path: str, voice: Optional[str] = None, 
                         providers: Optional[List[Dict[str, Any]]] = None, **kwargs) -> bool:
        """
        Tries to synthesize text using providers sequentially until one succeeds.
        Returns True on success, False if all providers fail.
        """
        active_providers = providers if providers is not None else self.providers
        if not active_providers:
            logger.error("TTSManager: No providers configured for synthesis")
            return False

        last_error = None
        for idx, prov in enumerate(active_providers):
            prov_name = prov.get("name", f"provider_{idx}")
            synth_func = prov.get("func")
            prov_voice = voice or prov.get("voice")

            if not synth_func:
                logger.warning(f"TTSManager: Provider '{prov_name}' has no 'func' defined, skipping.")
                continue

            logger.info(f"TTSManager: Trying TTS provider '{prov_name}' with voice '{prov_voice}'")
            try:
                # Build arguments for the provider function
                # Common signatures might expect (text, output_path, voice=...) or similar
                call_kwargs = dict(prov.get("kwargs", {}))
                call_kwargs.update(kwargs)
                if prov_voice:
                    call_kwargs["voice"] = prov_voice

                # Support both async and sync functions
                if asyncio.iscoroutinefunction(synth_func):
                    success = await synth_func(text, output_path, **call_kwargs)
                else:
                    success = await asyncio.to_thread(synth_func, text, output_path, **call_kwargs)

                if success:
                    logger.info(f"TTSManager: Successfully synthesized audio with provider '{prov_name}'")
                    return True
                else:
                    error_msg = f"Provider '{prov_name}' returned failure status without exception"
                    logger.warning(f"TTSManager: {error_msg}")
                    last_error = error_msg
                    record_tts_error(prov_name, error_msg, text=text)
            except Exception as e:
                error_msg = str(e)
                logger.warning(f"TTSManager: Provider '{prov_name}' failed with exception: {error_msg}")
                last_error = error_msg
                record_tts_error(prov_name, error_msg, text=text)

        logger.error(f"TTSManager: All TTS providers failed. Last error: {last_error}")
        return False

# Global default tts manager instance
_default_manager = TTSManager()

def get_tts_manager() -> TTSManager:
    return _default_manager

async def synthesize_with_fallback(text: str, output_path: str, voice: Optional[str] = None, 
                                   providers: Optional[List[Dict[str, Any]]] = None, **kwargs) -> bool:
    """Convenience function to run synthesis via the global or provided manager."""
    manager = _default_manager
    return await manager.synthesize(text, output_path, voice=voice, providers=providers, **kwargs)
