FROM node:22-alpine

WORKDIR /app

# Copy dependency files first for layer caching
# This layer is cached between builds if package.json/package-lock.json don't change
COPY package.json package-lock.json* ./

# Use npm install for flexibility (fails gracefully, handles lockfile variations)
# --omit=dev removed to avoid lockfile compatibility issues
RUN npm install

# Copy source code - this layer rebuilds only when source files change
COPY . .

EXPOSE 3000

# Development mode with hot reload
# Volume mounts in docker-compose (-./frontend:/app) override this for hot reloading
CMD ["npm", "run", "dev"]