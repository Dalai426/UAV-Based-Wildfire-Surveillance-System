# Wildfire Monitor dashboard

Wildfire Monitor is the Next.js dashboard for reviewing detections from the wildfire surveillance system. Operators sign in with Amazon Cognito to see incident locations, watch available evidence clips, and verify or close incidents.

## Run locally

You’ll need Node.js 20.9 or later, npm, a deployed dashboard API, and a user account in the project’s Cognito user pool.

Create `frontend/.env.local` with the values for your deployment. Use the `DashboardBackendUrl` output from the [dashboard backend stack](../cloud/dashboard_backend/template.yaml) for the API URL, including its `/prod` stage. The other two values come from the Cognito user pool and its app client.

```dotenv
NEXT_PUBLIC_API_URL=https://<api-id>.execute-api.<region>.amazonaws.com/prod
NEXT_PUBLIC_COGNITO_USER_POOL_ID=<user-pool-id>
NEXT_PUBLIC_COGNITO_USER_POOL_CLIENT_ID=<app-client-id>
```

From the repository root, run:

```bash
cd frontend
npm ci
npm run dev
```

Open [the local dashboard](http://localhost:3000) and sign in with your email and password. If prompted on first sign-in, choose a new password. From **Active detections**, select **Open details** to review an incident’s confidence, coordinates, and available footage.

## Temporary deployment on EC2

The team used these commands to update the dashboard during the temporary EC2 deployment.

```bash
ssh -i ~/.ssh/aws-bastion ec2-user@13.49.70.106
cd ~/UAV-Based-Wildfire-Surveillance-System/frontend
git pull origin main
npm install
npm run build
pm2 restart wildfire-dashboard
```
