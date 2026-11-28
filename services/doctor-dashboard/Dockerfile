# doctor-dashboard (UC4). Build from the REPO ROOT:
#   docker build -f services/doctor-dashboard/Dockerfile -t doctor-dashboard .
# kind: build with the tag doctor-dashboard:dev, then  kind load docker-image doctor-dashboard:dev --name apnea  (k8s/README.md)
# Python 3.12 (3.12-3.14 work, see requirements.txt)
FROM python:3.12-slim

WORKDIR /app
COPY services/doctor-dashboard/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY services/doctor-dashboard/dashboard.py services/doctor-dashboard/

ENV DATABASE_URL=postgresql://doctor_dashboard:dev_doctor_dashboard@postgres:5432/sleep_apnea \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    HOME=/tmp

# the page for the doctor
EXPOSE 8501
USER nobody
ENTRYPOINT ["streamlit", "run", "services/doctor-dashboard/dashboard.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]
