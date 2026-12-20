FROM mcr.microsoft.com/dotnet/sdk:10.0.301 AS build
WORKDIR /work
COPY Directory.Build.props global.json ./
COPY src/Simulator.csproj src/packages.lock.json src/
RUN dotnet restore src/Simulator.csproj --locked-mode
COPY src/*.cs src/
COPY src/Migrations/*.cs src/Migrations/
RUN dotnet publish src/Simulator.csproj --no-restore -c Release -o /app

FROM mcr.microsoft.com/dotnet/aspnet:10.0
WORKDIR /app
COPY --from=build /app .
USER app
ENTRYPOINT ["dotnet", "Simulator.dll"]
