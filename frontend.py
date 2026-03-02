import streamlit as st
import requests
import dotenv
import os

dotenv.load_dotenv()

BACKEND_URL = os.getenv("BACKEND_URL")

def main():
    st.title("NewsFlow AI")
    
    if 'topics' not in st.session_state:
        st.session_state.topics = []
    if 'input_key' not in st.session_state:
        st.session_state.input_key = 0
        
    with st.sidebar:
        st.header("Settings")
        source_type = st.selectbox(
            "Select News Source", 
            options=["both", "google news", "reddit"],
            format_func=lambda x: f"🌐 {x.capitalize()}" if x == "google news" else f"📑 {x.capitalize()}",
        )
        
    col1, col2 = st.columns([4, 1])
    with col1:
        new_topic = st.text_input(
            "Enter a topic to analyze",
            key=f"topic_input_{st.session_state.input_key}",
            placeholder="e.g. Artificial Intelligence"
        )
    with col2:
        add_disabled = len(st.session_state.topics) >= 2 or not new_topic.strip()
        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        if st.button("Add ➕", disabled=add_disabled):
            st.session_state.topics.append(new_topic.strip())
            st.session_state.input_key += 1
            st.rerun()

    if st.session_state.topics:
        st.subheader("Selected Topics")
        for i, topic in enumerate(st.session_state.topics[:3]):
            cols = st.columns([4, 1])
            cols[0].write(f"{i+1}. {topic}")
            if cols[1].button("Remove", key=f"remove_{i}"):
                del st.session_state.topics[i]
                st.rerun()
                
    st.markdown("---")
    st.subheader("Audio Generation")
    
    if st.button("Generate Summary", disabled=len(st.session_state.topics) == 0):
        if not st.session_state.topics:
            st.error("Please add at least one topic")
        else:
            with st.spinner("Analyzing topics and generating audio..."):
                try:
                    response = requests.post(
                        f"{BACKEND_URL}/generate-news-audio",
                        json={
                            "topics": st.session_state.topics,
                            "source_type": source_type
                        }
                    )

                    if response.status_code == 200:
                        st.audio(response.content, format="audio/mpeg")
                        st.download_button(
                            "Download Audio Summary",
                            data=response.content,
                            file_name="news-summary.mp3",
                            type="primary"
                        )
                    else:
                        handle_api_error(response)

                except requests.exceptions.ConnectionError:
                    st.error("Connection Error: Could not reach the backend server")
                except Exception as e:
                    st.error(f"Unexpected Error: {str(e)}")

    
def handle_api_error(response):
    try:
        error_detail = response.json().get("detail", "Unknown error")
        st.error(f"API Error ({response.status_code}): {error_detail}")
    except ValueError:
        st.error(f"Unexpected API Response: {response.text}")
        
if __name__ == "__main__":
    main()