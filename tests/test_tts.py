import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


def test_openai_tts():
    """Test OpenAI TTS audio generation"""
    print("="*60)
    print("Testing OpenAI TTS Audio Generation")
    print("="*60)
    
    # Check API key
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        print("OPENAI_API_KEY not found in .env file")
        return False
    
    print("OpenAI API key found")
    
    try:
        from utils import text_to_audio_openai
        
        # Test text
        test_text = "Hello! This is a test of the OpenAI text to speech system. If you can hear this message clearly, the audio generation is working perfectly."
        
        print(f"\nTest text: {test_text[:50]}...")
        print("\nGenerating audio with OpenAI TTS...")
        voices = ["alloy", "echo", "fable", "onyx", "nova", "shimmer"]
        
        print(f"\nAvailable voices: {', '.join(voices)}")
        print("Using voice: alloy")
        
        audio_path = text_to_audio_openai(
            text=test_text,
            voice="alloy",
            model="gpt-4o-mini-tts",  
            output_dir="audio"
        )
        
        if audio_path and Path(audio_path).exists():
            file_size = Path(audio_path).stat().st_size
            print(f"\nAudio generated successfully!")
            print(f"Saved to: {audio_path}")
            print(f"File size: {file_size:,} bytes ({file_size/1024:.2f} KB)")
            print(f"\n🎵 You can play this file with any audio player")
            return True
        else:
            print("Audio file was not created")
            return False
            
    except Exception as e:
        print(f"\nError: {str(e)}")
        import traceback
        traceback.print_exc()
        return False


if __name__ == "__main__":
    print("\n" + "="*60)
    print("OPENAI TTS TEST")
    print("="*60 + "\n")
    
    success = test_openai_tts()
    
    if success:
        print("\n" + "="*60)
        print("TEST PASSED - OpenAI TTS is working!")
        print("="*60)
        print("\nYou can now use this in your application:")
        print("  python backend.py")
    else:
        print("\n" + "="*60)
        print("TEST FAILED - Check errors above")
        print("="*60)
